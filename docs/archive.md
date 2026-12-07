# 阶段归档与公开边界

同一个 Git 仓库维护产品主线和完整研发历史。产品候选从已确认公开的 master
`64a7dc2d4a25078c1c56d19acd69486ac507550e` 创建，通过精确清单引入产品文件，不 merge 私有研发祖先。
`release/product-v0.1` 保留原研发 HEAD `68cbda822f4a5f26225713ce33a46ec0560c420e`。
`release/clean-main-v0.1` 是本次产品候选；本地 main 在确认不存在时指向最终候选。

下列 **annotated Tags 均仅本地保存，全部不在本轮公开许可内**。不能因为阶段报告可脱敏就推断其全部祖先可公开。

| 本地 Tag | 实际提交 | 完成工作与限制 | 当时文档位置 |
|---|---|---|---|
| `archive/phase5-evaluation` | `22119aa24020480fe9a7ea037a8b6cfaee1681bf` | Phase 5 diagnostic execution contract; results have separate denominators. | `docs/evaluation-vnext/; experiments/evaluation/phase5/` |
| `archive/phase6-runtime` | `09d0b38b92921ea081347a0f1c3eeff3cb5cf5d6` | Phase 6 offline closure: final 66 scored, 52 passed / 14 semantic failures; segmented versions. | `docs/vnext/offline-closure/` |
| `archive/phase7-wp0` | `b1d2741a1581072ab4fe1ecf9f9f22511b2ee543` | WP0 live diagnostics: 12 conditions, 11 Oracle passes; not a holdout. | `docs/vnext/phase7-wp0-live/` |
| `archive/final-core-v1` | `620a47d7baee68446c5e9197888d219948748275` | STOPPED: 50 terminal, 48 scored, 45 passes; wrapper failure and 64 unstarted retained. | `docs/vnext/final-core-benchmark/formal-live/` |
| `archive/final-core-v2` | `39cd8881ca26ebc7b2b1ad62aa65dd4dca2b6afd` | STOPPED: 8 terminal, 7 scored, 6 passes; policy stop and 106 unstarted retained. | `docs/vnext/final-core-benchmark/formal-live-v2/` |
| `archive/phase7-wp1` | `df20b6d7845cb30b77800ba2077a644889862ca3` | Trace Analyzer, Context Inspector and Mode Guide with historical and offline normal-run observation. | `docs/vnext/phase7-wp1/` |
| `archive/phase7-wp2` | `740bf44b6187019c5e146d2fb50b6327d1e1d012` | Local stdio MCP and deterministic Main: governed tools and human approval; no cross-process wake guarantee. | `docs/vnext/phase7-wp2/` |
| `archive/phase7-wp3` | `4f86eeb0d83eb7a03c1db21d8d83aebe34861019` | Bilingual product interface, safe local presets and independently installed wheel. | `docs/vnext/phase7-wp3/` |
| `archive/full-development` | `68cbda822f4a5f26225713ce33a46ec0560c420e` | Complete development HEAD before main organization; all original history retained. | `docs/vnext/phase8-release/; all development files` |

每个 Tag 固定已有提交的文件树，不伪造阶段快照。原始模型消息、Claim / 运行数据库、批准、部署签署、参考解和本机环境记录不进入产品当前树。
外部未跟踪证据仍在原私有位置，创建 Tag 不能替代其文件级归档。详细逐文件摘要映射保存在 Owner 的私有本地交付目录。

产品 main 包含源码、155 项原产品测试及最小助手、受控公开 fixture、正式文档、当前截图、CI、锁文件、许可与安全 Replay 投影。
历史 20 文件质量合同和完整研究测试继续留在归档中；main 不虚称验收已移出的历史对象。

**当前树干净不等于旧公共历史撤回。** 公开 master 的祖先已有部分研究请求、参考材料和本机路径记录。
本次保留该公共祖先，没有删除、重写、强推或改变仓库可见性；这些旧内容仍可能被访问。
新增产品提交不应引入其他私有研发祖先。任何历史整改与档案公开需另行审核并授权。

没有归档 Tag 已获批准公开；九个均保持本地。未来可选阶段的公开需检查完整可达内容，不能 `push --tags` 或 `push --mirror`。
原有公开 `v0.1.0` 指向旧提交，保持原样；本次不创建、移动或发布 Release Tag。见 [发布清单](product/release-checklist.md)。
