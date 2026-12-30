# Amber Memory 交接说明（2026-04-02）

这份文档给 Openclaw 直接读。

目标不是解释抽象理念，而是说明：
- 现在这套 Amber memory 已经改了什么
- 应该怎么测
- 什么时候可以覆盖正式库
- 还有哪些地方没做完

---

## 1. 本次已经完成的改动

### 1.1 把高风险测试入口改成了显式 DB 工作流

之前的问题是：
- `process_reextract.py` 默认直接打 `~/.amber/memory.db`
- 还会在非交互模式自动确认 `yes`
- `promote_candidates.py` 却默认打 repo 里的 `amber_memory.db`
- 结果就是“清空了生产 canonical，但 promote 到了另一个空库”

现在已经改成：
- 所有写库脚本都必须显式传 `--db`
- 正式库必须显式传 `--allow-prod-db`
- destructive 操作必须显式确认，或传 `--yes`
- `--dry-run` 现在是真正只读，不会再偷偷落库
- 新增了测试库和生产 rollout 脚本

相关脚本：
- `scripts/create_test_db.py`
- `scripts/process_reextract.py`
- `scripts/process_unprocessed_v2.py`
- `scripts/promote_candidates.py`
- `scripts/reset_test_sources.py`
- `scripts/rollout_test_db.py`
- `scripts/db_workflow.py`

### 1.2 Candidate-first pipeline 已经补成一条完整链路

当前推荐流程是：

1. 从正式库拷一份测试库
2. 在测试库上 reset 少量 source
3. re-extract 到 `candidate_memories`
4. 检查 candidate 数量和质量
5. promote 到 `contexts`
6. dry-run 检查 rollout
7. 确认后再覆盖正式库

### 1.3 Canonical schema 已经按 plan 补了一层

`contexts` 现在除了老字段，还支持：
- `confidence`
- `source_count`
- `last_verified_at`
- `stability`
- `person_id`
- `place_id`
- `conflict_group_id`

这些字段不是只在新建库里才有。
`storage/sqlite_store.py` 已经补了自动迁移逻辑，已有数据库在初始化时也会自动加这些列。

### 1.4 `people` 表已经加成最小可用版

已经新增 `people` 表，字段包括：
- `person_id`
- `canonical_name`
- `aliases_json`
- `source_names_json`
- `relation_to_frankie`
- `confidence`
- `taboo_level`
- `created_at / updated_at / last_seen_at`
- `meta`

当前不是完整 entity resolution，只是最小可用版：
- 优先用 `subject_guess / speaker_name`
- exact match 复用现有人物
- 否则创建新的 `person_id`

这层逻辑写在：
- `storage/sqlite_store.py`
- `session/compressor.py`

### 1.5 LLM 调用已经切到 OpenClaw 当前配置，不再硬编码 ARK

这轮又补了一层：
- 新增 `scripts/openclaw_llm.py`
- `scripts/process_reextract.py`
- `scripts/process_unprocessed_v2.py`

现在默认行为是：
- 直接读取 `~/.openclaw/openclaw.json`
- 默认跟随 `agents.defaults.model.primary`
- 当前实际 primary 是 `yunnet/claude-opus-4-6`
- 可以用 `--model-ref` 临时切到别的 provider/model
- 可以用 `--llm-timeout` 控制单次请求超时

也就是说，这两条主处理脚本已经不再依赖 ARK 环境变量：
- `scripts/process_reextract.py`
- `scripts/process_unprocessed_v2.py`

真实验证结果：
- `yunnet/claude-opus-4-6`：返回 `500 auth_not_found: no auth available`
- `yunyi-claude/claude-sonnet-4-6`：返回 `401 expired_api_key_error`
- `qclaw/modelroute`：返回 `403 账号尚未完成激活`
- `deepseek/deepseek-chat`：原本就有 billing 问题

所以现在 LLM 侧的真实问题已经很清楚：
- workflow 没问题
- DB 没问题
- OpenClaw 当前配置里的几个 provider 状态都有硬伤

---

## 2. 当前建议的标准操作流程

### 2.1 先创建测试库

```bash
cd /Users/zhezhang/.openclaw/workspace/amber-memory

python3 scripts/create_test_db.py \
  --source-db /Users/zhezhang/.amber/memory.db \
  --output-db /tmp/amber-test.db \
  --force
```

效果：
- 复制正式库到 `/tmp/amber-test.db`
- 自动补 candidate / people / canonical 新字段
- 打印源库和测试库统计

### 2.2 先重跑少量 source，不要一上来全量

按 source id 小样本测试：

```bash
python3 scripts/process_reextract.py \
  --db /tmp/amber-test.db \
  --source-id src_xxx \
  --reset-sources \
  --clear-candidates \
  --yes
```

默认会走 `openclaw.json` 的 primary。

如果要临时指定别的 OpenClaw model：

```bash
python3 scripts/process_reextract.py \
  --db /tmp/amber-test.db \
  --source-id src_xxx \
  --reset-sources \
  --clear-candidates \
  --yes \
  --model-ref yunyi-claude/claude-sonnet-4-6
```

如果只是看它准备做什么：

```bash
python3 scripts/process_reextract.py \
  --db /tmp/amber-test.db \
  --source-id src_xxx \
  --reset-sources \
  --clear-candidates \
  --dry-run
```

### 2.3 如果只是处理已有 unprocessed sources

```bash
python3 scripts/process_unprocessed_v2.py \
  --db /tmp/amber-test.db \
  --limit 100 \
  --yes
```

### 2.4 promote candidate 到 canonical

```bash
python3 scripts/promote_candidates.py \
  --db /tmp/amber-test.db \
  --limit 100 \
  --yes
```

如果要只看待 promote 的数量：

```bash
python3 scripts/promote_candidates.py \
  --db /tmp/amber-test.db \
  --dry-run
```

### 2.5 rollout 前必须先 dry-run

```bash
python3 scripts/rollout_test_db.py \
  --test-db /tmp/amber-test.db \
  --dry-run
```

这一步会检查：
- 测试库 sources 是否少于生产
- 测试库 canonical 是否为空
- 是否还有 pending candidate

### 2.6 真正覆盖正式库

```bash
python3 scripts/rollout_test_db.py \
  --test-db /tmp/amber-test.db \
  --allow-prod-db \
  --yes
```

它会先做两件事：
- 自动备份当前正式库
- 再用测试库覆盖正式库

---

## 3. 当前已知事实

### 3.1 正式库没有再被 destructive 覆盖

当前正式库还是：
- `~/.amber/memory.db`
- `contexts = 13128`
- `sources = 84575`

这次代码改造没有再去覆盖它。

### 3.2 正式库现在多了几个空表

在第一轮修 `dry-run` 之前，验证过程曾触发过一次 schema 初始化，所以正式库现在比原来多了空的：
- `candidate_memories`
- `taboos`
- 后续初始化时还会自动补 `people`

这不是数据覆盖，只是 schema 补齐。

### 3.3 当前最大的真实阻塞不是 workflow，而是 OpenClaw provider 本身

workflow 现在已经通了。

目前真正会让 candidate 产不出来的主要风险是：
- `yunnet/claude-opus-4-6` 返回 `auth_not_found`
- `yunyi-claude/claude-sonnet-4-6` 的 key 已过期
- `qclaw/modelroute` 账号未激活
- `deepseek/deepseek-chat` billing 有问题
- extraction prompt 返回非 JSON

也就是说，现在如果再失败，优先查模型和 LLM 调用，不要先怀疑 DB 流程。

另外现在已经修过一层：
- 如果 extraction 因为 LLM / provider 调用失败报错，source 不会再被错误地标成 processed
- 它会保留在 unprocessed，等待后续重试

---

## 4. 当前代码改动点

### 已修改
- `storage/sqlite_store.py`
- `core/context.py`
- `session/memory_extractor.py`
- `session/compressor.py`
- `scripts/process_reextract.py`
- `scripts/process_unprocessed_v2.py`
- `scripts/promote_candidates.py`

### 已新增
- `scripts/openclaw_llm.py`
- `scripts/db_workflow.py`
- `scripts/create_test_db.py`
- `scripts/reset_test_sources.py`
- `scripts/rollout_test_db.py`
- `AMBER_MEMORY_HANDOFF_2026-04-02.md`

---

## 5. 还没做完的部分

下面这些是下一阶段，不是这次没做，而是故意没继续硬推：

### 5.1 consolidation / dream job

现在还没有真正周期性地：
- 合并 alias
- 修正过时 canonical
- 刷新 narrative / MEMORY.md

这是下一阶段第一优先。

### 5.2 retrieval 还没有系统性输出 canonical 质量字段

虽然 canonical 里已经有：
- `confidence`
- `source_count`
- `stability`

但上层检索结果还没有统一把这些字段透传出来。

### 5.3 people resolution 还是最小版

现在只有：
- exact match
- minimal alias accumulation

还没有：
- alias clustering
- speaker / nickname / relation disambiguation
- person merge policy

---

## 6. Openclaw 接手时最应该做的事

按优先级排序：

1. 先修 OpenClaw 可用 provider
2. 优先修 `yunnet/claude-opus-4-6` 的 auth，或者换一个确实可用的 primary
3. 在测试库上跑 1-20 条 source，确认能稳定产出 candidate
4. 跑一轮 `promote_candidates.py`，检查 `contexts / people / candidate status`
5. 再决定要不要做 consolidation job
6. 最后才考虑把 retrieval 输出升级成带 `confidence/source_count/stability`

---

## 7. 推荐最小验收标准

只有满足下面 4 条，才建议覆盖正式库：

1. 测试库 `sources_total >= production.sources_total`
2. 测试库 `candidate_pending = 0`
3. 测试库 `contexts_total` 没有异常下降
4. 抽样检查新产出的 candidate / canonical 质量正常

---

## 8. 一句话总结

现在这套 Amber memory 已经从“容易误打生产库的实验脚本集合”，收成了一套可以按测试库流程推进的 candidate-first memory pipeline。

它还没有完全做完 dream / consolidation / 强实体解析，但已经具备了继续安全迭代的底座。
