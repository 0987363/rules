# 域名分流规则

在 [routing/](routing/) 维护源规则。OxiDNS 按域名选择国内或海外解析，Loon 按业务选择访问线路。通过 Worktrunk 提交时，[项目钩子](.config/wt.toml) 将源规则和生成文件放进同一次提交。

## 提交规则

需要 Worktrunk、已登录的 Codex CLI、Python 3.9+、curl 和 Docker。先暂存准备提交的改动，再运行以下命令。首次执行时请确认 Worktrunk 显示的项目钩子。

```sh
git add -p -- routing/
wt step commit --stage=none
```

新增文件用 `git add -- 文件路径` 暂存。若要先查看转换结果，运行 `wt hook pre-commit routing`，再用 `git diff --cached` 核对。直接运行 `git commit`、`wt step commit --dry-run` 或跳过项目钩子都不会触发转换。

- 钩子对比 HEAD 和暂存区，仅将新增、修改后的源规则交给只读的 `codex exec` 转换为 Loon 规则。只改 DNS 分类或云端点快照无需调用 Codex。删除和改名会同步清理旧分组。
- 默认下载并校验 [Loyalsoldier 的 geosite.dat](https://github.com/Loyalsoldier/v2ray-rules-dat)，也可以设置 `GEOSITE_DAT` 指向本地文件。同一份数据用于检查 DNS 规则覆盖范围、展开 Loon 订阅和验证 OxiDNS 配置。
- 钩子核对 Codex 的转换结果，在隔离容器中实际加载 OxiDNS 规则，然后只追加暂存受影响的生成文件。转换失败、校验失败或生成文件已有冲突编辑时会中止提交。手写 Loon 订阅保持独立。

## OxiDNS 在线解析规则

[oxidns/rules.yaml](oxidns/rules.yaml) 是唯一需要订阅的仓库文件。它通过 OxiDNS 的 [GeoSite 和 domain_set](https://oxidns.org/en/plugin-reference/provider/domain/) 加载分组与补充规则，运行时从 `/etc/oxidns/data/geosite.dat` 读取分组成员。普通域名清单无法直接解释 `geosite:google`。

### 首次命中顺序

| 优先级 | 解析方向 | 范围与示例 |
| --- | --- | --- |
| 01 | 国内 | AWS、Amazon、Azure、Microsoft、Apple 的大陆规则，国内网盘（`category-netdisk-cn`）、Windows 更新、飞书、`larkoffice.com`、青云存储、`ecotopiago.com` 和 `mootunego.com` |
| 02 | 海外 | 需要优先海外解析的例外，包括 Google 整组、香港及海外 OSS、Lark 国际版等 |
| 03 | 国内 | 通用 `geosite:cn` 分组 |

以上三段均未命中时，`rules_dns` 直接标记为海外解析。AWS 全球端点、Oracle 镜像仓库等无需再逐一列出。国内入口优先，例如 `larkoffice.com` 先于 `lark-global` 命中。第二段先于 `cn` 匹配，因此 `googleapis.cn`、`g.cn` 和 `oss-cn-hongkong.aliyuncs.com` 仍走海外。

选择国内解析时，核对用户实际使用的业务是否有稳定的大陆服务，例如更新文件分发、网银登录或音视频会议。仅有中文介绍页、国内落地页或一次成功的 HTTPS 响应，不能作为调整整组解析方向的依据。

生成器从 [大陆云平台清单](routing/00-cn-大陆云平台.list) 和 [国内解析专用清单](routing/00-dns-cn.list) 等规则提取第一级，保留 `apple@cn` 和 `apple-cn` 两个不同的选择器。国内上传清单中的四个青云存储端点沿用 `qsstor.com` 父域。已由通用 `cn` 覆盖且不会被第二级截走的条目不重复写入。

第二级参考 [通用国内清单](routing/03-cn.list) 之前的海外业务规则。除明确保留的 Google 整组外，生成时核对这些规则与当前域名库中 `cn` 的交集，排除第一级已覆盖的部分。GeoSite 分组按整组保留，普通域名和正则按源规则保留。这里的选择依据是已有分流优先级，网络稳定性需另行实测。更新域名库后可全量刷新以重新计算交集。

默认按源文件名中的 `cn` 标识国内域名。解析方向与访问线路不一致时，在文件中单独写一行 `# dns: cn` 或 `# dns: global`。例如 [国内上传清单](routing/00-bulk-国内上传大流量.list) 使用国内 DNS，Loon 仍走 `bulk`。

只指定解析方向时，使用 `routing/两位优先级-dns-cn.list` 或 `routing/两位优先级-dns-global.list`，按上述优先级参与 OxiDNS 生成，不写入 Loon。例如 `geosite:win-update` 在第一级使用国内解析，Loon 仍由 [大流量清单](routing/01-bulk-大流量.list) 处理下载。

### 主配置只需接入一次

先准备好 `geosite.dat` 和一份已验证的 `rules.yaml`。OxiDNS 在启动下载插件前读取 [include](https://oxidns.org/configuration/global/#include)，所以首次启动必须能读取本地文件。把下面的路径并入主配置顶层的 `include`。

```yaml
include:
  - /etc/oxidns/rules/rules.yaml
```

在请求处理序列的 `args` 中，将以下条目放在本地拦截、重写、内网域名处理和缓存之后，替换原有的公网分流。把 `resolve_cn` 和 `resolve_overseas` 替换为本机国内和海外解析序列的标签。

```yaml
- exec: "jump rules_dns"
- matches: "mark 10001"
  exec: "goto resolve_cn"
- matches: "mark 10002"
  exec: "goto resolve_overseas"
```

请为国内和海外解析分别保留请求标记 `10001`、`10002`。每次调用保留其他标记，只追加一个解析标记。未命中三段规则的查询也会带上 `10002`，无需额外配置海外兜底清单。上游、监听地址、认证和更新调度由本机配置管理。

### 定时下载和重载

发布到 `master` 后，下面的示例可并入本机 `plugins`。已有下载任务时也可以把 URL 加入现有下载清单并在更新后执行完整 `reload`。普通 `reload_provider` 只刷新数据，不会重新读取 YAML 中的选择器和顺序。详见 [OxiDNS 维护与调度](https://oxidns.org/plugin-reference/executor/maintenance/)。

```yaml
- tag: download_routing
  type: download
  args:
    startup_if_missing: false
    downloads:
      - url: "https://raw.githubusercontent.com/0987363/rules/master/oxidns/rules.yaml"
        dir: "/etc/oxidns/rules"
- tag: reload_routing
  type: reload
- tag: update_routing
  type: cron
  args:
    timezone: Asia/Shanghai
    jobs:
      - name: refresh_routing
        schedule: "40 6 * * *"
        executors:
          - "$download_routing"
          - "$reload_routing"
```

订阅文件能定义插件，只应加载可信来源。内置下载会覆盖本地文件，建议保留上一份可用配置。需要在替换前校验时，先下载到临时目录，用包含该文件的完整主配置验证通过，再原子替换并重载。

## Loon 加载顺序

源文件名为 `两位优先级-分流方式[-分类].list`。数字越小越先匹配，同级依次匹配 `bulk`、`cn`、`fast`。例如国内上传例外 `00-bulk` 先于大陆云平台 `00-cn`。只在同一编号、同一分流方式内合并和去重，所有 `02-fast-*.list` 都归入 `02-fast.list`。

将 [remote-rules.conf](loon/remote-rules.conf) 中的订阅按原顺序加入 `[Remote Rule]`。默认 `cn` 使用 `DIRECT`，请将 `bulk`、`fast` 对应到自己的策略组。已有手写订阅独立维护。

Loon 对已审核的云服务正则用 [AND 和 OR](https://nsloon.app/docs/Rule/logic_rule/) 组合平台后缀和业务关键词，或使用 [DOMAIN-WILDCARD](https://nsloon.app/docs/Rule/domain_rule/)（build 1008+）。`full:` 仍对应 `DOMAIN`。Google Play 下载正则只在同组父域已覆盖时省略。

## 云端点和覆盖范围

本地脚本按原正则筛选[端点快照](data/cloud-endpoints.json)。`listed` 是厂商文档或 SDK 直接列出的主机名，`derived` 是按官方地域和端点模板组合的候选地址，未逐一验证服务是否开通。

当前 27 条特殊正则在各分组中合计增加 63 行。行数随源规则和端点快照变化。只有与[已审核表达式](scripts/loon_logic.py)完整一致的规则才使用对应的简化方式。Codex 按给定后缀、关键词或通配符生成规则，钩子核对括号、分隔符、主机范围和分支完整性，拒绝裸关键词、漏项、重复或跨平台搭配。S3 仅在同一优先级和线路内按后缀合并，删除的分支不会单独贡献关键词。

只有与已审核的 S3 正则完全一致时，钩子才接受 Codex 返回的 `@s3` 指令。本地模板在同一条 `OR` 内用 `DOMAIN-WILDCARD,s3.*` 匹配开头的 `s3` 标签，用 `DOMAIN-KEYWORD,.s3.` 匹配中间的 `s3` 标签。两者都受外层平台后缀限制，避免将标识以 `s3` 结尾的 API Gateway 主机分给存储线路。

仅在 `amazonaws.com` 下，`s3-` 必须位于开头或点号之后。`DOMAIN-WILDCARD,s3-*` 和 `DOMAIN-KEYWORD,.s3-` 放在同一个 `OR` 内，避免把 `ns3-` 和负载均衡器名称里的 `-s3-` 分给存储线路。`amazonaws.eu`、`api.aws` 和 `api.amazonwebservices.eu` 仍用 `DOMAIN-KEYWORD,s3-`。

简化会改变部分主机的分流。ECR 使用带点号的关键词，避免误命中 `secretsmanager`。其他服务的主机名如含 `s3express` 或 `objectstorage.` 仍可能走 bulk。Google 的 `*-storage.googleapis.com`、Oracle 镜像及政府云控制台、ChatGPT 的通配符允许 `*` 跨越点号。阿里云 OSS 继续按公网清单逐端点匹配，未列出的公网地域可能落到 cn。

生成时，终端按分组显示近似或部分覆盖的数量，并逐条列出 Loon 未转换的正则。

| 厂商 | 官方资料及范围 |
| --- | --- |
| AWS | [ECR](https://docs.aws.amazon.com/general/latest/gr/ecr.html)、[S3](https://docs.aws.amazon.com/general/latest/gr/s3.html)、[S3 Express](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-express-Regions-and-Zones.html)、[S3 Vectors](https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-regions-quotas.html) 和 [SDK](https://github.com/boto/botocore/tree/develop/botocore/data)。用端点表核验覆盖。简化匹配也允许未列出的地域和可用区。 |
| Google Cloud | [位置端点](https://docs.cloud.google.com/storage/docs/locational-endpoints) 用通配符，[区域端点](https://docs.cloud.google.com/storage/docs/regional-endpoints) 用 `rep.googleapis.com` 与 `storage.` 组合。 |
| 阿里云 | [OSS 公网及双栈表](https://www.alibabacloud.com/help/en/oss/user-guide/regions-and-endpoints) 和[公网接入点](https://www.alibabacloud.com/help/en/oss/developer-reference/getaccesspoint)。香港和海外不加入内网或 PrivateLink。 |
| Oracle | 核对 [OCIR 区域端点和别名](https://docs.oracle.com/en-us/iaas/Content/Registry/Concepts/registryprerequisites.htm)、[OCR 区域镜像](https://container-registry.oracle.com/ords/ocr/ba/os/oraclelinux)、[对象存储专用端点](https://docs.oracle.com/en-us/iaas/Content/Object/Concepts/dedicatedendpoints.htm) 和各主权云清单。镜像仓库包括 Jovanovac、欧盟主权云和美英政府云。 |
| 华为云 | [OBS 表 3](https://support.huaweicloud.com/usermanual-obs/obs_41_0003.html) 的大陆区域、双栈和专线模板。快照保留人工核对的地域表，简化规则按含 `cn-` 的 OBS 关键词匹配。 |

常规提交不会联网刷新云厂商目录。更新时先核对华为云表 3 和脚本中的模板来源，再运行以下命令，检查新增及移除的端点后暂存快照。Worktrunk 会按暂存的快照重新生成受影响的 Loon 清单。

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
