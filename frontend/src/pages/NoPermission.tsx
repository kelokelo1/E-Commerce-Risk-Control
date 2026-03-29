import { Result, Button } from "antd";
import { Link } from "react-router-dom";

export default function NoPermission() {
  return (
    <Result
      status="403"
      title="403"
      subTitle="当前角色没有访问该页面的权限，或页面不存在。"
      extra={<Button type="primary"><Link to="/dashboard">返回态势大盘</Link></Button>}
    />
  );
}
