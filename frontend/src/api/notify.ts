/**
 * antd 静态方法桥接。
 *
 * antd v5 的 `message.xxx` / `Modal.xxx` 静态调用无法消费 ConfigProvider 的主题与语言上下文，
 * 会打印 "Static function can not consume context like dynamic theme" 警告。
 * 这里在 <App> 内部通过 App.useApp() 拿到实例并注册到模块级，非组件代码（如 axios 拦截器）即可复用同一实例。
 */
import type { MessageInstance } from "antd/es/message/interface";
import type { ModalStaticFunctions } from "antd/es/modal/confirm";
import type { NotificationInstance } from "antd/es/notification/interface";

interface StaticApi {
  message: MessageInstance;
  modal: Omit<ModalStaticFunctions, "warn">;
  notification: NotificationInstance;
}

let holder: StaticApi | null = null;

export function registerStaticApi(api: StaticApi): void {
  holder = api;
}

export const notify = {
  success(content: string) {
    holder?.message.success(content);
  },
  error(content: string) {
    holder?.message.error(content);
  },
  warning(content: string) {
    holder?.message.warning(content);
  },
  info(content: string) {
    holder?.message.info(content);
  },
  get message(): MessageInstance | null {
    return holder?.message ?? null;
  },
};
