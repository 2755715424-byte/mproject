# audiobook-service（听书核心业务事实服务）

- **来源项目**：替代原 `电商小二` 的 `ecommerce-service`
- **默认端口**：`8001`
- **核心职责**：
  - 管理专辑（`albums`）、章节音频（`chapters`）、VIP 订阅（`vip_subscriptions`）、订单（`orders`）、播放历史（`user_play_history`）与售后退款（`after_sales`）
  - 为 `ai-service` 提供只读查询接口（强制校验透传的用户 JWT）
  - 执行经用户页面确认后的写操作（取消自动续费、申请误扣费/版权下架退款、加入书架）
