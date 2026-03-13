"""演示数据与风险场景生成器。

四类风险场景 + 正常对照，全部由确定性随机种子生成，可复现（PRD 第 10 节）。
每个事件都带标签、场景标签与事实来源，写入 dataset_samples 供模型训练与回测使用。
"""
from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

CST = timezone(timedelta(hours=8))

PRODUCTS = [
    {"sku": "SKU-PHONE-001", "name": "旗舰手机 Pro 256G", "category": "3c", "price": "5999.00", "high_value": True, "stock": 500},
    {"sku": "SKU-LAPTOP-002", "name": "轻薄笔记本 14 寸", "category": "3c", "price": "4599.00", "high_value": True, "stock": 300},
    {"sku": "SKU-SNEAKER-003", "name": "限量联名球鞋", "category": "apparel", "price": "1299.00", "high_value": True, "stock": 200},
    {"sku": "SKU-MILK-004", "name": "进口纯牛奶 12 盒", "category": "grocery", "price": "89.90", "high_value": False, "stock": 50000},
    {"sku": "SKU-TSHIRT-005", "name": "基础款圆领 T 恤", "category": "apparel", "price": "59.00", "high_value": False, "stock": 20000},
    {"sku": "SKU-HEADSET-006", "name": "降噪蓝牙耳机", "category": "3c", "price": "899.00", "high_value": False, "stock": 5000},
]

COUPONS = [
    {"code": "CP-NEW-100", "name": "新人满 500 减 100", "face_value": "100.00", "threshold": "500.00", "high_value": False},
    {"code": "CP-PROMO-500", "name": "大促满 3000 减 500", "face_value": "500.00", "threshold": "3000.00", "high_value": True},
    {"code": "CP-SUPER-1000", "name": "超级补贴券 1000 元", "face_value": "1000.00", "threshold": "5000.00", "high_value": True},
]

NORMAL_IPS = ["198.51.100.10", "198.51.100.11", "198.51.100.12", "198.51.100.13", "203.0.113.5", "203.0.113.6"]
FRAUD_IPS = ["203.0.113.77", "203.0.113.78", "203.0.113.79", "203.0.113.80"]
NORMAL_ADDRESSES = [
    "浙江省杭州市西湖区文三路 100 号 3 幢 501",
    "江苏省南京市鼓楼区中山北路 88 号 12 层",
    "广东省深圳市南山区科技园南路 5 号 A 座 1801",
]
FRAUD_ADDRESSES = [
    "上海市浦东新区张江高科技园区博云路 2 号 6 号楼 302",
    "北京市朝阳区望京西路 48 号院 7 号楼 1904",
    "广东省广州市天河区体育西路 103 号 21 层 2103",
    "四川省成都市武侯区天府大道北段 1700 号 8 栋 902",
]


@dataclass
class GeneratedEvent:
    payload: dict[str, Any]
    label: int
    scenario_tag: str
    label_source: str = "synthetic_scenario"
    # 事件时间必须与 payload 中的 eventTime 一致。
    # 早期实现单独维护该字段（default_factory=now），与 payload 脱节后导致 seed_demo
    # 结算历史退款时用的是"生成时刻 + 1 天"而不是"事件时间 + 1 天"，结算时间落到未来，
    # 使「同地址多次退款成功」这类特征在事件当时恒为 0——恶意退款场景的关键证据实际从未生效。
    event_time: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __post_init__(self) -> None:
        raw = self.payload.get("eventTime")
        if isinstance(raw, str):
            parsed = datetime.fromisoformat(raw)
            self.event_time = parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        elif isinstance(raw, datetime):
            self.event_time = raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)


@dataclass
class GeneratedUser:
    user_id: str
    nickname: str
    phone: str
    registered_at: datetime
    register_ip: str
    register_device_id: str
    register_source: str
    email: str



def _mark(ev: "GeneratedEvent", scenario: str | None, source: str = "") -> "GeneratedEvent":
    """把事件标记为某个作弊场景的正样本。

    早期实现只在「关键事件」（领券、下单、退款）上手动打标，导致同一批作弊账号的
    登录与支付事件仍被当作正常样本（label=0）。这会同时污染两件事：
      1. 模型训练集的标签质量；
      2. 误伤率统计（被拦截的作弊登录会被算成"正常用户被误伤"）。
    这里统一由事件生成入口打标，避免遗漏。
    """
    if scenario:
        ev.label = 1
        ev.scenario_tag = scenario
        ev.label_source = source or f"synthetic_scenario:{scenario}"
    return ev


class DemoDatasetBuilder:
    """确定性构建演示数据集。"""

    def __init__(self, seed: int = 20260928, anchor: datetime | None = None) -> None:
        self.rng = random.Random(seed)
        self.seed = seed
        self.anchor = anchor or datetime.now(timezone.utc)
        self.users: list[GeneratedUser] = []
        self.events: list[GeneratedEvent] = []
        self._seq = 0

    # ------------------------------------------------------------ 工具
    def _id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}_{self.seed}_{self._seq:06d}"

    def _ts(self, days_ago: float) -> datetime:
        return self.anchor - timedelta(days=days_ago)

    def _add_user(
        self, *, days_ago: float, ip: str, device: str, source: str = "organic", tag: str = ""
    ) -> GeneratedUser:
        idx = len(self.users) + 1
        user = GeneratedUser(
            user_id=f"U{self.seed % 1000:03d}{idx:04d}",
            nickname=f"用户{idx:04d}{tag}",
            phone=f"138{self.rng.randint(10000000, 99999999)}",
            registered_at=self._ts(days_ago),
            register_ip=ip,
            register_device_id=device,
            register_source=source,
            email=f"user{idx:04d}@demo.local",
        )
        self.users.append(user)
        return user

    def _base(self, event_type: str, user: GeneratedUser, ts: datetime, *, ip: str, device: str,
              device_env: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "eventId": self._id("EVT"),
            "eventType": event_type,
            "userId": user.user_id,
            "eventTime": ts.isoformat(),
            "deviceId": device,
            "ip": ip,
            "traceId": self._id("TR"),
            "environment": "prod-demo",
            "protocolVersion": "1.0",
            "deviceEnv": device_env or {"os": "Android 13", "model": "Pixel 7", "appVersion": "3.2.1"},
        }

    def _login(self, user, ts, ip, device, ok=True, env=None, scenario=None,
               source="") -> GeneratedEvent:
        p = self._base("login", user, ts, ip=ip, device=device, device_env=env)
        p["loginResult"] = "success" if ok else "fail"
        p["authMethod"] = "password"
        if not ok:
            p["failReason"] = "bad_credential"
        return _mark(GeneratedEvent(p, 0, "normal_login"), scenario, source)

    def _coupon(self, user, ts, ip, device, template: dict, env=None, scenario=None,
                source="") -> GeneratedEvent:
        p = self._base("coupon_receive", user, ts, ip=ip, device=device, device_env=env)
        p["couponId"] = self._id("CPN")
        p["templateCode"] = template["code"]
        p["channel"] = "app"
        p["faceValue"] = {"value": template["face_value"], "currency": "CNY"}
        return _mark(GeneratedEvent(p, 0, "normal_coupon"), scenario, source)

    def _order(self, user, ts, ip, device, product: dict, address: str, phone: str,
               qty: int = 1, env=None, scenario=None,
               source="") -> tuple[GeneratedEvent, dict[str, Any]]:
        p = self._base("order_create", user, ts, ip=ip, device=device, device_env=env)
        order_id = self._id("ORD")
        amount = (Decimal(product["price"]) * qty).quantize(Decimal("0.01"))
        p.update({
            "orderId": order_id, "sku": product["sku"], "quantity": qty,
            "amount": {"value": str(amount), "currency": "CNY"},
            "receiverPhone": phone, "receiverAddress": address,
        })
        return _mark(GeneratedEvent(p, 0, "normal_order"), scenario, source), {
            "orderId": order_id, "amount": amount, "product": product}

    def _pay(self, user, ts, ip, device, order: dict, env=None, scenario=None,
             source="") -> GeneratedEvent:
        p = self._base("order_pay", user, ts, ip=ip, device=device, device_env=env)
        p.update({
            "orderId": order["orderId"], "paymentId": self._id("PAY"),
            "amount": {"value": str(order["amount"]), "currency": "CNY"}, "channel": "wallet",
        })
        return _mark(GeneratedEvent(p, 0, "normal_pay"), scenario, source)

    def _refund(self, user, ts, ip, device, order: dict, address: str, phone: str,
                reason: str = "no_longer_needed", env=None, scenario=None,
                source="") -> GeneratedEvent:
        p = self._base("after_sale_apply", user, ts, ip=ip, device=device, device_env=env)
        p.update({
            "refundId": self._id("RFD"), "orderId": order["orderId"],
            "refundAmount": {"value": str(order["amount"]), "currency": "CNY"},
            "reasonCode": reason, "receiverPhone": phone, "receiverAddress": address,
        })
        return _mark(GeneratedEvent(p, 0, "normal_refund"), scenario, source)

    # ------------------------------------------------------------ 场景
    def build_normal_controls(self) -> None:
        """正常对照：家庭/办公共享网络、正常高频买家、合理售后。"""
        # 1) 家庭共享网络：3 个账号同 IP 同地址，正常节奏
        home_ip, home_addr = "198.51.100.10", NORMAL_ADDRESSES[0]
        family_devices = ["DEV-FAMILY-A", "DEV-FAMILY-B", "DEV-FAMILY-C"]
        for i, dev in enumerate(family_devices):
            u = self._add_user(days_ago=400 - i * 30, ip=home_ip, device=dev, source="organic", tag="正常家庭")
            for d in range(6):
                ts = self._ts(20 - d * 3 + i * 0.2)
                self.events.append(self._login(u, ts, home_ip, dev))
                if d % 2 == 0:
                    ev, _ = self._order(
                        u, ts + timedelta(minutes=4), home_ip, dev,
                        PRODUCTS[3 + (d % 3)], home_addr, u.phone, qty=2,
                    )
                    self.events.append(ev)

        # 2) 正常高频买家：大量下单但无退款，行为规律
        buyer = self._add_user(days_ago=800, ip="198.51.100.11", device="DEV-BUYER-01", tag="正常高频")
        for d in range(14):
            ts = self._ts(25 - d * 1.5)
            self.events.append(self._login(buyer, ts, "198.51.100.11", "DEV-BUYER-01"))
            ev, order = self._order(
                buyer, ts + timedelta(minutes=3), "198.51.100.11", "DEV-BUYER-01",
                PRODUCTS[d % len(PRODUCTS)], NORMAL_ADDRESSES[1], buyer.phone, qty=1,
            )
            self.events.append(ev)
            self.events.append(self._pay(buyer, ts + timedelta(minutes=6), "198.51.100.11", "DEV-BUYER-01", order))

        # 3) 正常售后：单次合理退款
        shopper = self._add_user(days_ago=300, ip="198.51.100.12", device="DEV-SHOP-01", tag="正常售后")
        ts = self._ts(9)
        self.events.append(self._login(shopper, ts, "198.51.100.12", "DEV-SHOP-01"))
        ev, order = self._order(shopper, ts + timedelta(minutes=2), "198.51.100.12", "DEV-SHOP-01",
                                PRODUCTS[4], NORMAL_ADDRESSES[2], shopper.phone, qty=1)
        self.events.append(ev)
        self.events.append(self._pay(shopper, ts + timedelta(minutes=5), "198.51.100.12", "DEV-SHOP-01", order))
        ev = self._refund(shopper, ts + timedelta(days=2), "198.51.100.12", "DEV-SHOP-01",
                          order, NORMAL_ADDRESSES[2], shopper.phone, reason="wrong_item")
        ev.label, ev.scenario_tag = 0, "normal_refund"
        self.events.append(ev)

        # 4) 办公网络：5 人在同一出口 IP 正常办公（验证「共享 IP ≠ 欺诈」）
        office_ip = "198.51.100.13"
        for i in range(5):
            u = self._add_user(days_ago=200 + i, ip=office_ip, device=f"DEV-OFFICE-{i:02d}", tag="正常办公")
            for d in range(4):
                ts = self._ts(18 - d * 4 + i * 0.3)
                self.events.append(self._login(u, ts, office_ip, f"DEV-OFFICE-{i:02d}"))
                ev, _ = self._order(u, ts + timedelta(minutes=8), office_ip, f"DEV-OFFICE-{i:02d}",
                                    PRODUCTS[3], NORMAL_ADDRESSES[i % 3], u.phone, qty=1)
                self.events.append(ev)


    def build_medium_risk_context(self) -> None:
        """正常用户处在高风险上下文（新设备 + 代理网络，例如出差 / 旅行）。

        这些事件**不是作弊**（label=0），但身份不确定性风险落在中风险区间，
        应当进入二次验证而不是直接拦截。加入这一场景有两个目的：
          1. 演示 Challenge 闭环（README 明确要求保留该决策分支）；
          2. 作为反例说明"规则命中不等于欺诈"——旧设备历史 + 正常消费行为表明账号可信。
        """
        for i in range(4):
            home_ip = NORMAL_IPS[i % len(NORMAL_IPS)]
            home_device = f"DEV-HOME-{i:02d}"
            u = self._add_user(days_ago=180 + i * 10, ip=home_ip, device=home_device, tag="正常出差")
            # 先有一段正常的常用设备登录历史，证明账号本身可信
            for d in range(3):
                ts_old = self._ts(40 - d * 8 - i)
                self.events.append(self._login(u, ts_old, home_ip, home_device))
                order_ev, _ = self._order(u, ts_old + timedelta(minutes=6), home_ip, home_device,
                                          PRODUCTS[3], NORMAL_ADDRESSES[i % 3], u.phone, qty=1)
                self.events.append(order_ev)
            # 出差：从全新设备 + 代理网络登录（环境特征触发身份不确定性风险）
            travel_ip = f"198.51.100.{200 + i}"
            travel_device = f"DEV-TRAVEL-{i:02d}"
            ts = self._ts(0.30 - i * 0.01)
            env = {"os": "iOS 17", "model": "iPhone 15", "vpn": True, "appVersion": "3.2.1"}
            self.events.append(self._login(u, ts, travel_ip, travel_device, env=env))


    def build_shared_address_gray_zone(self) -> None:
        """正常用户与作弊团伙共用收货地址（同住一栋公寓楼 / 家人代收）。

        这类用户会被"同收货地址多账号退款聚集"规则命中，但本人行为完全正常
        （老账号、常用设备、正常消费与支付），证据不足以直接判定欺诈。
        正确的处置是**转人工审核（Review）**而不是自动拦截。

        加入这一场景有三个目的：
          1. 补齐 Review 决策分支的演示样本；
          2. 体现"关联不等于确认欺诈，需人工核查"的处理原则（PRD FR-11）；
          3. 让模型面对真实的灰色地带——否则合成数据过于可分，模型输出会退化成 0/100 两极。
        该用户标签为 0（非作弊），属于模型的困难样本。
        """
        addr = FRAUD_ADDRESSES[2]
        home_ip = NORMAL_IPS[1]
        device = "DEV-NEIGHBOR-01"
        u = self._add_user(days_ago=420, ip=home_ip, device=device, tag="同址正常用户")
        # 长期正常消费与支付历史
        for d in range(4):
            ts = self._ts(20 - d * 4)
            self.events.append(self._login(u, ts, home_ip, device))
            ev, order = self._order(u, ts + timedelta(minutes=5), home_ip, device,
                                    PRODUCTS[0], addr, u.phone, qty=1)
            self.events.append(ev)
            if d < 3:
                self.events.append(self._pay(u, ts + timedelta(minutes=9), home_ip, device, order))
        # 一次合理的高额退款（商品运输途中损坏）
        ts = self._ts(0.25)
        self.events.append(self._login(u, ts, home_ip, device))
        ev, order = self._order(u, ts + timedelta(minutes=2), home_ip, device,
                                PRODUCTS[0], addr, u.phone, qty=1)
        self.events.append(ev)
        self.events.append(self._pay(u, ts + timedelta(minutes=4), home_ip, device, order))
        self.events.append(self._refund(u, ts + timedelta(minutes=10), home_ip, device,
                                        order, addr, u.phone, reason="damaged"))

    def build_coupon_farming(self) -> None:
        """场景 1：大促羊毛党批量领券（同设备 + 同代理 IP 聚集）。"""
        device = "DEV-FARM-COUPON-01"
        ip = FRAUD_IPS[0]
        base = self._ts(0.35)
        env = {"os": "Android 12", "model": "emulator-x86", "emulator": True, "root": True,
               "hook": True, "appVersion": "3.2.1"}
        for i in range(8):
            u = self._add_user(days_ago=0.30 + i * 0.001, ip=ip, device=device,
                               source="promo_landing", tag="羊毛党")
            ts = base + timedelta(seconds=i * 12)
            # 同一作弊账号的所有事件（登录/领券）都必须是正样本，否则会污染训练标签与误伤统计
            src_tag = "synthetic_scenario:同设备同IP批量领券"
            self.events.append(self._login(u, ts, ip, device, env=env,
                                           scenario="coupon_farming", source=src_tag))
            self.events.append(self._coupon(u, ts + timedelta(seconds=5), ip, device, COUPONS[2],
                                            env=env, scenario="coupon_farming", source=src_tag))

    def build_scalper_stockpiling(self) -> None:
        """场景 2：黄牛多账号集中抢购高价值商品，收货地址聚集。"""
        device = "DEV-SCALPER-01"
        ip = FRAUD_IPS[1]
        address = FRAUD_ADDRESSES[0]  # 黄牛专用聚集地址，与其它场景隔离
        phone = "13900001111"
        product = PRODUCTS[2]
        base = self._ts(0.22)
        for i in range(6):
            u = self._add_user(days_ago=0.20 + i * 0.001, ip=ip, device=device,
                               source="seckill", tag="黄牛")
            ts = base + timedelta(seconds=i * 25)
            src_tag = "synthetic_scenario:同地址同设备集中囤货"
            self.events.append(self._login(u, ts, ip, device,
                                           scenario="scalper_stockpiling", source=src_tag))
            ev, _ = self._order(u, ts + timedelta(seconds=6), ip, device, product, address, phone,
                                qty=5, scenario="scalper_stockpiling", source=src_tag)
            self.events.append(ev)

    def build_fake_transaction(self) -> None:
        """场景 3：虚假交易刷单（关联账户在同一设备/IP 反复形成交易）。"""
        device = "DEV-BRUSH-01"
        ip = FRAUD_IPS[2]
        address = FRAUD_ADDRESSES[1]
        base = self._ts(0.12)
        members = []
        for i in range(5):
            u = self._add_user(days_ago=0.10 + i * 0.001, ip=ip, device=device,
                               source="invite", tag="刷单")
            members.append(u)
        for round_no in range(4):
            for i, u in enumerate(members):
                ts = base + timedelta(minutes=round_no * 9 + i)
                src_tag = "synthetic_scenario:关联账户循环刷单"
                self.events.append(self._login(u, ts, ip, device,
                                               scenario="fake_transaction", source=src_tag))
                ev, order = self._order(u, ts + timedelta(seconds=20), ip, device,
                                        PRODUCTS[(round_no + i) % 3], address, "13700002222", qty=1,
                                        scenario="fake_transaction", source=src_tag)
                self.events.append(ev)
                self.events.append(self._pay(u, ts + timedelta(seconds=50), ip, device, order,
                                             scenario="fake_transaction", source=src_tag))

    def build_refund_fraud(self) -> None:
        """场景 4：高价值商品恶意退款（同地址多账号历史退款聚集）。"""
        device = "DEV-REFUND-01"
        address = FRAUD_ADDRESSES[2]
        refund_ip = FRAUD_IPS[3]
        phone = "13600003333"
        base = self._ts(6.0)
        # 4 个关联账号先制造已完成的高额退款历史（已退款成功 = 既成事实）
        for i in range(4):
            u = self._add_user(days_ago=120 + i, ip=refund_ip, device=device,
                               source="organic", tag="退款团伙")
            ts = base + timedelta(hours=i * 3)
            src_tag = "synthetic_scenario:同地址高额退款聚集"
            self.events.append(self._login(u, ts, refund_ip, device,
                                           scenario="refund_fraud", source=src_tag))
            ev, order = self._order(u, ts + timedelta(minutes=4), refund_ip, device,
                                    PRODUCTS[0], address, phone, qty=1,
                                    scenario="refund_fraud", source=src_tag)
            self.events.append(ev)
            self.events.append(self._pay(u, ts + timedelta(minutes=9), refund_ip, device, order,
                                         scenario="refund_fraud", source=src_tag))
            refund = self._refund(u, ts + timedelta(days=1), refund_ip, device, order,
                                  address, phone, reason="not_received",
                                  scenario="refund_fraud", source=src_tag)
            self.events.append(refund)
            self._settled_refunds = getattr(self, "_settled_refunds", [])
            self._settled_refunds.append(refund.payload["refundId"])

        # 主犯：当前案件，短时间内连续发起高额「未收到货」退款
        main = self._add_user(days_ago=3, ip=refund_ip, device=device, tag="退款主犯")
        for i in range(3):
            ts = self._ts(0.05) + timedelta(minutes=i * 7)
            src_tag = "synthetic_scenario:高频高额退款"
            self.events.append(self._login(main, ts, refund_ip, device,
                                           scenario="refund_fraud", source=src_tag))
            ev, order = self._order(main, ts + timedelta(minutes=1), refund_ip, device,
                                    PRODUCTS[i % 2], address, phone, qty=1,
                                    scenario="refund_fraud", source=src_tag)
            self.events.append(ev)
            self.events.append(self._pay(main, ts + timedelta(minutes=2), refund_ip, device, order,
                                         scenario="refund_fraud", source=src_tag))
            self.events.append(self._refund(main, ts + timedelta(minutes=5), refund_ip, device, order,
                                            address, phone, reason="not_received",
                                            scenario="refund_fraud", source=src_tag))

    def build(self) -> tuple[list[GeneratedUser], list[GeneratedEvent], list[str]]:
        self.build_normal_controls()
        self.build_medium_risk_context()
        self.build_shared_address_gray_zone()
        self.build_coupon_farming()
        self.build_scalper_stockpiling()
        self.build_fake_transaction()
        self.build_refund_fraud()
        self.events.sort(key=lambda e: e.payload["eventTime"])
        return self.users, self.events, list(getattr(self, "_settled_refunds", []))


SIMULATION_TEMPLATES: list[dict[str, Any]] = [
    {
        "name": "羊毛党 - 同设备批量领券",
        "scenario": "coupon_farming",
        "expectation": "命中「同设备领券账号数」与「同IP领券聚集」规则，判定 Reject",
        "event": {
            "eventId": "SIM-COUPON-0001", "eventType": "coupon_receive",
            "userId": "U900001", "businessActionId": "CPN-SIM-001",
            "eventTime": None, "deviceId": "DEV-FARM-COUPON-01", "ip": "203.0.113.77",
            "environment": "simulation", "protocolVersion": "1.0",
            "deviceEnv": {"emulator": True, "root": True, "hook": True, "os": "Android 12"},
            "couponId": "CPN-SIM-0001", "templateCode": "CP-SUPER-1000", "channel": "app",
            "faceValue": {"value": "1000.00", "currency": "CNY"},
        },
    },
    {
        "name": "黄牛 - 多账号同地址囤货",
        "scenario": "scalper_stockpiling",
        "expectation": "命中「同地址关联账号数」「同设备下单频次」，判定 Review 或 Reject",
        "event": {
            "eventId": "SIM-SCALP-0001", "eventType": "order_create",
            "userId": "U900002", "businessActionId": "ORD-SIM-001",
            "eventTime": None, "deviceId": "DEV-SCALPER-01", "ip": "203.0.113.78",
            "environment": "simulation", "protocolVersion": "1.0",
            "orderId": "ORD-SIM-0001", "sku": "SKU-SNEAKER-003", "quantity": 5,
            "amount": {"value": "6495.00", "currency": "CNY"},
            "receiverPhone": "13900001111",
            "receiverAddress": "上海市浦东新区张江高科技园区博云路 2 号 6 号楼 302",
        },
    },
    {
        "name": "刷单 - 关联账户循环交易",
        "scenario": "fake_transaction",
        "expectation": "命中「同设备账号数」「同IP账号数」聚集规则",
        "event": {
            "eventId": "SIM-BRUSH-0001", "eventType": "order_create",
            "userId": "U900003", "businessActionId": "ORD-SIM-002",
            "eventTime": None, "deviceId": "DEV-BRUSH-01", "ip": "203.0.113.79",
            "environment": "simulation", "protocolVersion": "1.0",
            "orderId": "ORD-SIM-002", "sku": "SKU-PHONE-001", "quantity": 1,
            "amount": {"value": "5999.00", "currency": "CNY"},
            "receiverPhone": "13700002222",
            "receiverAddress": "北京市朝阳区望京西路 48 号院 7 号楼 1904",
        },
    },
    {
        "name": "恶意退款 - 高额频繁未收到货",
        "scenario": "refund_fraud",
        "expectation": "命中「同地址高额退款聚集」「退款申请率异常」，转人工审核",
        "event": {
            "eventId": "SIM-REFUND-0001", "eventType": "after_sale_apply",
            "userId": "U900004", "businessActionId": "RFD-SIM-001",
            "eventTime": None, "deviceId": "DEV-REFUND-01", "ip": "203.0.113.80",
            "environment": "simulation", "protocolVersion": "1.0",
            "refundId": "RFD-SIM-0001", "orderId": "ORD-SIM-003",
            "refundAmount": {"value": "5999.00", "currency": "CNY"},
            "reasonCode": "not_received", "receiverPhone": "13600003333",
            "receiverAddress": "广东省广州市天河区体育西路 103 号 21 层 2103",
        },
    },
    {
        "name": "正常对照 - 家庭共享网络",
        "scenario": "normal_shared_network",
        "expectation": "共享 IP 不构成欺诈事实，应判 Pass",
        "event": {
            "eventId": "SIM-NORMAL-0001", "eventType": "order_create",
            "userId": "U900005", "businessActionId": "ORD-SIM-004",
            "eventTime": None, "deviceId": "DEV-FAMILY-A", "ip": "198.51.100.10",
            "environment": "simulation", "protocolVersion": "1.0",
            "orderId": "ORD-SIM-004", "sku": "SKU-MILK-004", "quantity": 2,
            "amount": {"value": "179.80", "currency": "CNY"},
            "receiverPhone": "13800000001",
            "receiverAddress": "浙江省杭州市西湖区文三路 100 号 3 幢 501",
        },
    },
    {
        "name": "中风险 - 新设备登录",
        "scenario": "new_device_login",
        "expectation": "新设备 + 环境异常 → 中风险，触发 Challenge 二次验证",
        "event": {
            "eventId": "SIM-CHALLENGE-0001", "eventType": "login",
            "userId": "U900006", "businessActionId": "AUTH-SIM-001",
            "eventTime": None, "deviceId": "DEV-UNKNOWN-NEW", "ip": "198.51.100.99",
            "environment": "simulation", "protocolVersion": "1.0",
            "deviceEnv": {"os": "Android 11", "model": "Unknown", "vpn": True, "hook": True},
            "loginResult": "success", "authMethod": "password",
        },
    },
]
