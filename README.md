# 域名分流规则

在 [routing/](routing/) 维护源规则。通过 Worktrunk 提交时，[项目钩子](.config/wt.toml) 在本地调用 Codex，将规则和生成文件放进同一次提交。推送后客户端即可从仓库更新订阅。

## 提交规则

需要 Worktrunk、已登录的 Codex CLI、Python 3.9+、curl 和 Docker。先暂存准备提交的改动，再运行以下命令。首次执行时请确认 Worktrunk 显示的项目钩子。

```sh
git add -p -- routing/
wt step commit --stage=none
```

新增文件用 `git add -- 文件路径` 暂存。若要先查看转换结果，运行 `wt hook pre-commit routing`，再用 `git diff --cached` 核对。直接运行 `git commit`、`wt step commit --dry-run` 或跳过项目钩子都不会触发转换。

- 钩子对比 HEAD 和暂存区，只把新增、修改后的规则交给只读的 `codex exec`。删除和改名会同步清理旧分组。仅改注释或无关文件时跳过转换。
- 受影响分组的 GeoSite 由本地 OxiDNS 展开。默认下载并校验 [Loyalsoldier 的 geosite.dat](https://github.com/Loyalsoldier/v2ray-rules-dat)，也可以设置环境变量 `GEOSITE_DAT` 指向本地文件。其他分组沿用已提交的展开结果。
- 钩子核对 Codex 的转换结果，在隔离容器中实际加载 OxiDNS 规则，然后只追加暂存受影响的生成文件。转换失败、校验失败或生成文件已有冲突编辑时会中止提交。手写 Loon 订阅保持独立。

## 加载顺序

源文件名为 `两位优先级-分流方式[-分类].list`。数字越小越先匹配，同级依次匹配 `bulk`、`cn`、`fast`。例如国内上传例外 `00-bulk` 先于大陆云平台 `00-cn`。只在同一编号、同一分流方式内合并和去重，所有 `02-fast-*.list` 都归入 `02-fast.list`。

| 客户端 | 加载方式 |
| --- | --- |
| OxiDNS | 把 [oxidns/](oxidns/) 中的 `.list` 放到 `/etc/oxidns/rules/`，将 [sequence.yaml](oxidns/sequence.yaml) 的条目放在请求处理 `sequence` 的 `args` 中，位于默认出口之前。将 `goto` 指向自己配置的 `bulk`、`cn`、`fast` 序列。 |
| Loon | 将 [remote-rules.conf](loon/remote-rules.conf) 中的订阅按原顺序加入 `[Remote Rule]`。默认 `cn` 使用 `DIRECT`，请将 `bulk`、`fast` 对应到自己的策略组。已有手写订阅独立维护。 |

OxiDNS 保留 `domain:`、`full:`、`keyword:`、`regexp:`。Loon 分别使用 `DOMAIN-SUFFIX`、`DOMAIN`、`DOMAIN-KEYWORD`，正则只在能完整转换成域名规则时展开。部分规则使用 [DOMAIN-WILDCARD](https://nsloon.app/docs/Rule/domain_rule/)，需要 Loon build 1008 或更高版本。

[未转换的正则](loon/unconverted.txt) 按原分组列出，仅供核对，不要订阅。受影响的主机可能在 Loon 命中后续规则或默认策略。例如可变地域的 S3 端点可能落入 AWS 整组。OxiDNS 仍保留这些正则。

## 测试与全量刷新

运行单元测试后，可用第二条命令按工作区内容全量刷新域名库和规则。全量刷新使用本地转换器，不调用 Codex，也不自动暂存。

```sh
python3 -B -m unittest discover -s scripts -v
python3 -B scripts/generate.py
```

复用已有域名库时运行 `python3 -B scripts/generate.py --geosite /path/to/geosite.dat`。
