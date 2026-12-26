# kb-service（听书音文多模态 RAG 知识库）

- **来源项目**：改编自 `D:\桌面\项目\02、掌柜智库\kb_0716-master`
- **默认端口**：`8003`
- **核心职责**：
  - 导入 LangGraph 扩展：`NodeAudioASR`（音频转写带毫秒级时间戳）、`NodeMDImg`（VL 解析书籍插图/思维导图）、章节+时间窗切片与 Milvus 入库
  - 查询 LangGraph 升级：隐式播放上下文（`current_album_id`、`current_chapter_no`）与同名版本消歧、稠密+稀疏混合检索、HyDE、条件触发 MCP 联网搜索、RRF + Rerank 断崖截断
  - 统一返回带 `[Sx]` 出处与音频时间戳锚点的 `AudioChunk`（模型使用通用大模型，重点靠检索与重排提准）
