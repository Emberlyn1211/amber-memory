# Amber 以人为核心记忆系统 V2 规范

*发布日期：2026-04-03*  
*状态：Draft for Implementation*  
*适用对象：Amber / OpenClaw / Watchlace*  
*替代范围：替代旧 `contexts` 九维分类为核心的主架构设计；旧方案仅保留为历史参考，不再继续扩展。*

## 1. 目标

构建一套以“人”为核心的长期记忆系统，使任意接入该系统的 agent 能够：

- 识别并维护“我”、“联系人”、“群”的长期画像
- 追踪人与人之间的关系变化和互动历史
- 打通微信文本、视觉拍摄、音频说话人等多模态证据
- 在对话前自动召回相关人物、关系、场景和近期事件
- 为未来的新产品能力提供统一内核，而不是为每个功能单独造一套 memory

本规范只定义记忆内核，不定义具体产品消费层。

## 2. 本次架构调整结论

### 2.1 废弃项

以下设计不再作为 V2 的主架构继续发展：

- 旧 `contexts` 作为唯一长期记忆主表
- `person / activity / place / object / preference / thought / pattern / goal ...` 九维分类作为核心骨架
- 以“摘要条目”为主，而非以“实体 / 关系 / 事件”为主的数据组织方式
- 双路径漂移的 embedding 写法
- 以产品场景驱动 memory 层级扩展的做法

### 2.2 保留项

以下资产保留并迁移利用：

- 原始微信 source 数据
- 现有 ingestion 能力
- 抽取、去重、candidate-first 的经验
- `abstract / overview / content` 多粒度表达思想
- scene / persona 作为高层抽象的方向

### 2.3 新的内核层级

V2 内核只保留四层：

1. `L0 Evidence`
2. `L1 Memory Atoms`
3. `L2 Scene`
4. `L3 Entity Profile`

另外增加两个横切子系统：

- `Identity Resolution`
- `Relationship Graph`

## 3. 设计原则

### 3.1 以人和关系为主，不以消息为主

系统主轴应为：

- `entity`：我 / 某个人 / 某个群
- `relationship`：我和某个人、人与群、人与人之间的关系
- `interaction`：发生过的互动
- `scene`：承载关系与事件的长期语境
- `profile`：对实体或关系的高层总结

### 3.2 多模态统一进入证据层

所有输入统一进入 L0：

- 微信消息
- 图片
- 音频
- 视频片段
- OCR
- ASR
- 人脸检测
- 声纹检测

### 3.3 结构化主索引优先

V2 使用以下存储职责划分：

- `SQLite`：权威主索引、关系层、检索层
- 文件系统 / 对象存储：原始图片、音频、视频等二进制载荷
- `JSONL`：事件账本、导出、回放；不作为唯一主库

### 3.4 先做可追溯，再做聪明

每条 memory atom、scene、profile 都必须能追溯回 source evidence。

### 3.5 错认人比漏认人更危险

跨微信、视觉、声纹的身份合并必须支持：

- 候选匹配
- 置信度
- 人工确认
- 撤销和重算

## 4. 数据模型

## 4.1 L0 Evidence

### 4.1.1 `source_events`

记录所有原始输入事件。

建议字段：

- `id`
- `source_type`
  可选值：`wechat_message | photo_capture | audio_capture | video_capture | ocr_result | asr_result | system_note`
- `origin`
- `occurred_at`
- `ingested_at`
- `session_key`
- `group_entity_id`
- `speaker_entity_id`
- `raw_text`
- `raw_payload_json`
- `status`

### 4.1.2 `source_assets`

记录原始载荷，不直接把大文件塞进主表。

建议字段：

- `id`
- `source_event_id`
- `asset_type`
  可选值：`image | audio | video | transcript | thumbnail`
- `uri`
- `mime_type`
- `sha256`
- `duration_ms`
- `width`
- `height`
- `metadata_json`

### 4.1.3 `source_segments`

记录按时间和场景切分后的连续片段。

建议字段：

- `id`
- `segment_type`
  可选值：`chat_window | visual_segment | audio_segment | mixed_segment`
- `start_at`
- `end_at`
- `scene_hint`
- `group_entity_id`
- `primary_entity_ids_json`
- `summary`

### 4.1.4 `source_detections`

记录基于 asset / segment 的检测结果。

建议字段：

- `id`
- `source_asset_id`
- `source_segment_id`
- `detection_type`
  可选值：`face | speaker | ocr | object | place | emotion | screen`
- `payload_json`
- `embedding_ref`
- `confidence`

## 4.2 Identity Resolution

### 4.2.1 `entities`

统一的人、群、自己。

建议字段：

- `id`
- `entity_type`
  可选值：`self | person | group`
- `display_name`
- `status`
- `created_at`
- `updated_at`

### 4.2.2 `entity_identities`

实体的外部身份映射。

建议字段：

- `id`
- `entity_id`
- `identity_type`
  可选值：`wechat_user | wechat_group | alias | phone | email | face_cluster | voiceprint`
- `identity_value`
- `confidence`
- `is_primary`
- `verified_at`
- `metadata_json`

### 4.2.3 `face_clusters`

建议字段：

- `id`
- `embedding_ref`
- `sample_asset_ids_json`
- `first_seen_at`
- `last_seen_at`
- `confidence`

### 4.2.4 `voiceprints`

建议字段：

- `id`
- `embedding_ref`
- `sample_asset_ids_json`
- `first_seen_at`
- `last_seen_at`
- `confidence`

### 4.2.5 `entity_matches`

候选匹配池。

建议字段：

- `id`
- `match_type`
  可选值：`wechat_to_face | wechat_to_voice | face_to_voice | alias_merge | person_merge`
- `left_ref`
- `right_ref`
- `confidence`
- `status`
  可选值：`pending | auto_confirmed | human_confirmed | rejected`
- `evidence_json`
- `created_at`

## 4.3 L1 Memory Atoms

### 4.3.1 分类

V2 的 atom 分类固定为以下六类：

- `identity`
- `preference`
- `episodic`
- `relationship`
- `instruction`
- `commitment`

旧九维分类不再作为核心结构，只能作为迁移期的 `legacy_tag`。

### 4.3.2 `memory_atoms`

建议字段：

- `id`
- `atom_type`
- `subject_entity_id`
- `object_entity_id`
- `counterparty_entity_id`
- `group_entity_id`
- `scene_id`
- `abstract`
- `overview`
- `content`
- `confidence`
- `importance`
- `valid_from`
- `valid_to`
- `source_event_id`
- `source_segment_id`
- `legacy_category`
- `metadata_json`
- `created_at`
- `updated_at`

说明：

- `subject_entity_id` 是该 atom 的主语
- `object_entity_id` 适用于“关系指向对象”
- `counterparty_entity_id` 适用于“互动对手方”
- `group_entity_id` 用于群环境

### 4.3.3 `memory_evidence`

建议字段：

- `id`
- `memory_atom_id`
- `source_event_id`
- `source_asset_id`
- `excerpt`
- `offset_start`
- `offset_end`
- `confidence`

### 4.3.4 `memory_edges`

建议字段：

- `id`
- `from_atom_id`
- `to_atom_id`
- `relation_type`
- `weight`
- `evidence_json`

## 4.4 Relationship Graph

### 4.4.1 `relationship_edges`

建议字段：

- `id`
- `src_entity_id`
- `dst_entity_id`
- `relationship_type`
- `closeness_score`
- `trust_score`
- `tension_score`
- `status`
- `last_interaction_at`
- `last_positive_signal_at`
- `last_negative_signal_at`
- `summary`
- `updated_at`

### 4.4.2 `interaction_events`

建议字段：

- `id`
- `interaction_type`
  可选值：`wechat_chat | face_to_face | phone_call | group_chat | shared_activity`
- `scene_id`
- `source_segment_id`
- `actor_entity_id`
- `counterparty_entity_id`
- `group_entity_id`
- `started_at`
- `ended_at`
- `summary`
- `sentiment_score`
- `outcome`

### 4.4.3 `interaction_rollups`

建议字段：

- `id`
- `entity_a_id`
- `entity_b_id`
- `window_type`
  可选值：`7d | 30d | 90d | all_time`
- `interaction_count`
- `last_interaction_at`
- `positive_count`
- `negative_count`
- `open_loops_count`
- `summary`

## 4.5 L2 Scene

### 4.5.1 作用

Scene 不是功能菜单，也不是旧分类标签。

Scene 是长期语境容器，用于承载：

- 一组相关人物
- 一段连续主题
- 一串相关事件
- 一段关系演化

### 4.5.2 `scene_blocks`

建议字段：

- `id`
- `scene_type`
  可选值：`relationship | project | social_group | life_domain | family | health`
- `title`
- `summary`
- `heat`
- `status`
- `current_state`
- `created_at`
- `updated_at`

### 4.5.3 `scene_members`

建议字段：

- `id`
- `scene_id`
- `entity_id`
- `role`
- `weight`

### 4.5.4 `scene_memory_links`

建议字段：

- `id`
- `scene_id`
- `memory_atom_id`
- `link_type`
- `weight`

## 4.6 L3 Entity Profile

### 4.6.1 `entity_profiles`

适用于自己、某个人、某个群。

建议字段：

- `id`
- `subject_entity_id`
- `subject_type`
- `profile_kind`
  可选值：`stable | current_state | interaction_protocol`
- `content`
- `version`
- `derived_from_json`
- `updated_at`

### 4.6.2 `relationship_profiles`

建议字段：

- `id`
- `entity_a_id`
- `entity_b_id`
- `content`
- `version`
- `derived_from_json`
- `updated_at`

## 5. 处理流程

### 5.1 Ingest

1. 微信消息进入 `source_events`
2. 图片/音频进入 `source_assets`
3. 视觉 / 声纹 / OCR / ASR 结果进入 `source_detections`
4. 原始输入按时间和场景切分进入 `source_segments`

### 5.2 Resolve

1. 解析微信联系人、群、备注名
2. 生成 face cluster / voiceprint
3. 建立 `entity_matches`
4. 确认实体映射并更新 `entities / entity_identities`

### 5.3 Extract

从 segment/event 中抽取 `memory_atoms`：

- 谁是谁
- 谁喜欢什么
- 谁和谁发生了什么
- 我和谁关系变化了
- 谁还欠着什么开放回路

### 5.4 Consolidate

1. atom 挂入 scene
2. scene 做 merge / refresh
3. scene 产出 scene summary / navigation

### 5.5 Profile

1. 基于 scene 生成 `entity_profiles`
2. 基于 interaction + relationship 生成 `relationship_profiles`

### 5.6 Recall

对话前召回顺序：

1. 识别当前 query 相关 entity
2. 取该 entity / 关系的 profile
3. 取相关 scene
4. 取最近 atom 和 interaction
5. 拼装上下文

## 6. 对旧数据的处理策略

## 6.1 原则

V2 不在旧 `contexts` 架构上继续叠加开发。

处理方式：

- 旧库归档
- 新架构新表或新库重建
- 以 `sources` 和原始证据为主做 backfill

## 6.2 旧库保留方式

建议：

- 保留旧 `memory.db` 为只读归档
- 新开发使用新库文件，例如：`memory_v2.db`

原因：

- 避免旧 schema 和新 schema 混写
- 避免迁移期脚本误删历史数据
- 允许重复 backfill 和验证

## 6.3 旧 `contexts` 的命运

旧 `contexts` 不再作为 V2 的权威数据源。

可做两种用途：

- 仅作为迁移参考样本
- 在需要时导出为训练/评估集，用于检查 V2 提取质量

## 7. 重跑与落数规范

## 7.1 重跑对象

首轮重跑只基于这些原始数据：

- 微信消息源
- 现有照片 / 音频素材
- OCR / ASR 可重建结果

不基于旧 `contexts` 直接灌新表。

## 7.2 Backfill 顺序

1. 初始化 V2 schema
2. 导入或映射 `entities`
3. 导入原始 `source_events / source_assets`
4. 跑 `source_segments`
5. 跑 face / voice / OCR / ASR detection
6. 跑 identity resolution
7. 跑 atom extraction
8. 跑 relationship graph
9. 跑 scene consolidation
10. 跑 entity / relationship profile generation
11. 做抽样 QA

## 7.3 QA 指标

至少验证：

- 同一联系人是否被错误拆分
- 不同联系人是否被错误合并
- 某个重要关系是否有 interaction timeline
- 某个群内关键人物是否能被正确识别和关联
- 微信文本和视觉线索是否能汇到同一 entity
- profile 是否能从 scene 推导，而不是从单条消息直接臆造

## 8. 开发顺序

## 8.1 Phase A：Schema 与实体层

先完成：

- `entities`
- `entity_identities`
- `source_events`
- `source_assets`
- `source_segments`
- `source_detections`

## 8.2 Phase B：Atom 与关系层

再完成：

- `memory_atoms`
- `memory_evidence`
- `relationship_edges`
- `interaction_events`
- `interaction_rollups`

## 8.3 Phase C：Scene 与 Profile

最后完成：

- `scene_blocks`
- `scene_members`
- `scene_memory_links`
- `entity_profiles`
- `relationship_profiles`

## 9. Amber 实施说明

Amber 后续开发应遵循：

- 不再为旧 `contexts` 增加新语义
- 不再把旧九维分类扩展成更大的分类树
- 新脚本默认只写 V2 表或 V2 数据库
- scene / profile 必须基于 atom 和 evidence 生成
- identity resolution 先做候选匹配，后做确认
- 任何会清空或重跑数据的脚本必须只作用于 V2 测试库，验证后再打正式库

## 10. Amber 使用说明

Amber / OpenClaw 使用该系统时，默认读法为：

1. 识别 query 里的目标人物 / 群
2. 读取该 `entity_profile`
3. 读取相关 `relationship_profile`
4. 读取相关 `scene`
5. 读取最近 `memory_atoms` 与 `interaction_events`

不再默认从“全库摘要条目”里直接做关键词搜索作为主路径。

## 11. 本规范与腾讯方案的关系

本规范借鉴腾讯方案的部分：

- L0/L1/L2/L3 分层思想
- before-recall / after-capture hook 思路
- scheduler 节奏控制
- scene 归纳
- profile 从 scene 生成
- 混合检索

本规范不直接复制腾讯方案的部分：

- 不以 JSONL 作为唯一主库
- 不以 Markdown 作为唯一 scene 主存储
- 不把 profile 只做成“用户自己”的单人画像
- 不保留其三分类作为我们的最终 atom 分类

## 12. 最终结论

Amber V2 的定义应当是：

**一套以人为核心、跨模态可识别、关系可演化、可供任意 agent 接入的长期记忆内核。**

旧 `contexts` 九维体系到此为止，不再继续演化为主架构。  
后续开发和重跑，统一按本规范执行。
