# 域名分流规则

在 [routing/](routing/) 维护源规则。通过 Worktrunk 提交时，[项目钩子](.config/wt.toml) 在本地调用 Codex，将规则和生成文件放进同一次提交。推送后客户端即可从仓库更新订阅。

## 提交规则

需要 Worktrunk、已登录的 Codex CLI、Python 3.9+、curl 和 Docker。先暂存准备提交的改动，再运行以下命令。首次执行时请确认 Worktrunk 显示的项目钩子。

```sh
git add -p -- routing/
wt step commit --stage=none
```

新增文件用 `git add -- 文件路径` 暂存。若要先查看转换结果，运行 `wt hook pre-commit routing`，再用 `git diff --cached` 核对。直接运行 `git commit`、`wt step commit --dry-run` 或跳过项目钩子都不会触发转换。

- 钩子对比 HEAD 和暂存区，仅将新增、修改后的源规则交给只读的 `codex exec` 转换为 Loon 规则。OxiDNS 直接沿用暂存的源规则原文。删除和改名会同步清理旧分组。只改注释或无关文件时跳过转换。
- 只更新云端点快照时，钩子在本地按暂存的快照重新生成各组 Loon 规则，包括从 GeoSite 展开的历史正则，无需调用 Codex。
- 受影响分组的 GeoSite 由本地 OxiDNS 展开。默认下载并校验 [Loyalsoldier 的 geosite.dat](https://github.com/Loyalsoldier/v2ray-rules-dat)，也可以设置环境变量 `GEOSITE_DAT` 指向本地文件。其他分组沿用已提交的展开结果。
- 钩子核对 Codex 的转换结果，在隔离容器中实际加载 OxiDNS 规则，然后只追加暂存受影响的生成文件。转换失败、校验失败或生成文件已有冲突编辑时会中止提交。手写 Loon 订阅保持独立。

## 加载顺序

源文件名为 `两位优先级-分流方式[-分类].list`。数字越小越先匹配，同级依次匹配 `bulk`、`cn`、`fast`。例如国内上传例外 `00-bulk` 先于大陆云平台 `00-cn`。只在同一编号、同一分流方式内合并和去重，所有 `02-fast-*.list` 都归入 `02-fast.list`。

| 客户端 | 加载方式 |
| --- | --- |
| OxiDNS | 把 [oxidns/](oxidns/) 中的 `.list` 放到 `/etc/oxidns/rules/`，将 [sequence.yaml](oxidns/sequence.yaml) 的条目放在请求处理 `sequence` 的 `args` 中，位于默认出口之前。将 `goto` 指向自己配置的 `bulk`、`cn`、`fast` 序列。 |
| Loon | 将 [remote-rules.conf](loon/remote-rules.conf) 中的订阅按原顺序加入 `[Remote Rule]`。默认 `cn` 使用 `DIRECT`，请将 `bulk`、`fast` 对应到自己的策略组。已有手写订阅独立维护。 |

OxiDNS 保留 `domain:`、`full:`、`keyword:`、`regexp:`。Loon 对已审核的云服务正则用 [AND 和 OR](https://nsloon.app/docs/Rule/logic_rule/) 组合平台后缀和业务关键词，或使用 [DOMAIN-WILDCARD](https://nsloon.app/docs/Rule/domain_rule/)（build 1008+）。`full:` 仍对应 `DOMAIN`。Google Play 下载正则只在同组父域已覆盖时省略。

## 云端点和覆盖范围

本地脚本按原正则筛选[端点快照](data/cloud-endpoints.json)。`listed` 是厂商文档或 SDK 直接列出的主机名，`derived` 是按官方地域和端点模板组合的候选地址，未逐一验证服务是否开通。

当前 27 条特殊正则在各分组中合计增加 63 行。行数随源规则和端点快照变化。只有与[已审核表达式](scripts/loon_logic.py)完整一致的规则才使用对应的简化方式。Codex 按给定后缀、关键词或通配符生成规则，钩子核对括号、分隔符、主机范围和分支完整性，拒绝裸关键词、漏项、重复或跨平台搭配。S3 仅在同一优先级和线路内按后缀合并，删除的分支不会单独贡献关键词。

只有与已审核的 S3 正则完全一致时，钩子才接受 Codex 返回的 `@s3` 指令。本地模板在同一条 `OR` 内用 `DOMAIN-WILDCARD,s3.*` 匹配开头的 `s3` 标签，用 `DOMAIN-KEYWORD,.s3.` 匹配中间的 `s3` 标签。两者都受外层平台后缀限制，避免将标识以 `s3` 结尾的 API Gateway 主机分给存储线路。

仅在 `amazonaws.com` 下，`s3-` 必须位于开头或点号之后。`DOMAIN-WILDCARD,s3-*` 和 `DOMAIN-KEYWORD,.s3-` 放在同一个 `OR` 内，避免把 `ns3-` 和负载均衡器名称里的 `-s3-` 分给存储线路。`amazonaws.eu`、`api.aws` 和 `api.amazonwebservices.eu` 仍用 `DOMAIN-KEYWORD,s3-`。

简化会改变部分主机的分流。ECR 使用带点号的关键词，避免误命中 `secretsmanager`。其他服务的主机名如含 `s3express` 或 `objectstorage.` 仍可能走 bulk。Google 的 `*-storage.googleapis.com`、Oracle 镜像及政府云控制台、ChatGPT 的通配符允许 `*` 跨越点号。阿里云 OSS 继续按公网清单逐端点匹配，未列出的公网地域可能落到 cn。

生成时，终端按分组显示近似或部分覆盖的数量，并逐条列出 Loon 未转换的正则。OxiDNS 保留原正则。

| 厂商 | 官方资料及范围 |
| --- | --- |
| AWS | [ECR](https://docs.aws.amazon.com/general/latest/gr/ecr.html)、[S3](https://docs.aws.amazon.com/general/latest/gr/s3.html)、[S3 Express](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-express-Regions-and-Zones.html)、[S3 Vectors](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-regions-quotas.html) 和 [SDK](https://github.com/boto/botocore/tree/develop/botocore/data)。用端点表核验覆盖。简化匹配也允许未列出的地域和可用区。 |
| Google Cloud | [位置端点](https://docs.cloud.google.com/storage/docs/locational-endpoints) 用通配符，[区域端点](https://docs.cloud.google.com/storage/docs/regional-endpoints) 用 `rep.googleapis.com` 与 `storage.` 组合。 |
| 阿里云 | [OSS 公网及双栈表](https://www.alibabacloud.com/help/en/oss/user-guide/regions-and-endpoints) 和[公网接入点](https://www.alibabacloud.com/help/en/oss/developer-reference/getaccesspoint)。香港和海外不加入内网或 PrivateLink。 |
| Oracle | [服务端点](https://docs.oracle.com/en-us/iaas/api/)、[专用端点](https://docs.oracle.com/en-us/iaas/Content/Object/Concepts/dedicatedendpoints.htm) 和各主权云的独立清单。原镜像正则仅匹配 `oraclecloud.com`，未包含 `ocir.eu-jovanovac-1.oci.oraclecloud20.com`。 |
| 华为云 | [OBS 表 3](https://support.huaweicloud.com/usermanual-obs/obs_41_0003.html) 的大陆区域、双栈和专线模板。快照保留人工核对的地域表，简化规则按含 `cn-` 的 OBS 关键词匹配。 |

常规提交不会联网刷新云厂商目录。更新时先核对华为云表 3 和脚本中的模板来源，再运行以下命令，检查新增及移除的端点后暂存快照。Worktrunk 会按暂存的快照重新生成受影响的 Loon 清单和报告。

```sh
python3 -B scripts/refresh_endpoints.py
git diff -- data/cloud-endpoints.json
git add -- data/cloud-endpoints.json
wt step commit --stage=none
```

## 全量刷新

以下命令按工作区内容全量刷新域名库和规则。全量刷新使用本地转换器，不调用 Codex，也不自动暂存。

```sh
python3 -B scripts/generate.py
```

复用已有域名库时运行 `python3 -B scripts/generate.py --geosite /path/to/geosite.dat`。
