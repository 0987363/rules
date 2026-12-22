# 域名分流规则

在 [routing/](routing/) 维护源规则。推送到 `master` 后，[GitHub Actions](https://github.com/0987363/rules/actions/workflows/routing.yml) 下载并校验 [Loyalsoldier 的 geosite.dat](https://github.com/Loyalsoldier/v2ray-rules-dat)，用 OxiDNS 展开 GeoSite 选择器，再生成并校验两套规则。只有产物变化时才回写 `master`。也可以在 Actions 页面手动运行以更新域名库。

## 加载顺序

源文件名为 `两位优先级-分流方式[-分类].list`。数字越小越先匹配，同级依次匹配 `bulk`、`cn`、`fast`。例如国内上传例外 `00-bulk` 先于大陆云平台 `00-cn`。只在同一编号、同一分流方式内合并和去重，所有 `02-fast-*.list` 都归入 `02-fast.list`。

| 客户端 | 加载方式 |
| --- | --- |
| OxiDNS | 把 [oxidns/](oxidns/) 中的 `.list` 放到 `/etc/oxidns/rules/`，将 [sequence.yaml](oxidns/sequence.yaml) 的条目放在请求处理 `sequence` 的 `args` 中，位于默认出口之前。将 `goto` 指向自己配置的 `bulk`、`cn`、`fast` 序列。 |
| Loon | 将 [remote-rules.conf](loon/remote-rules.conf) 中的订阅按原顺序加入 `[Remote Rule]`。默认 `cn` 使用 `DIRECT`，请将 `bulk`、`fast` 对应到自己的策略组。已有手写订阅独立维护。 |

OxiDNS 保留 `domain:`、`full:`、`keyword:`、`regexp:`。Loon 分别使用 `DOMAIN-SUFFIX`、`DOMAIN`、`DOMAIN-KEYWORD`，正则只在能完整转换成域名规则时展开。部分规则使用 [DOMAIN-WILDCARD](https://nsloon.app/docs/Rule/domain_rule/)，需要 Loon build 1008 或更高版本。

[未转换的正则](loon/unconverted.txt) 按原分组列出，仅供核对，不要订阅。受影响的主机可能在 Loon 命中后续规则或默认策略。例如可变地域的 S3 端点可能落入 AWS 整组。OxiDNS 仍保留这些正则。

## 本地验证

需要 Python 3.9+、curl 和 Docker。生成器会在无外网的临时容器中加载整套 OxiDNS 规则，成功后才替换带生成标记的文件。

```sh
python3 -B -m unittest discover -s scripts -v
python3 -B scripts/generate.py
```

复用已有域名库时运行 `python3 -B scripts/generate.py --geosite /path/to/geosite.dat`。
