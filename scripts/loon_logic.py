"""把相同业务的地域端点合并成有域名边界的 Loon 逻辑规则。"""

from collections import defaultdict
from fnmatch import fnmatchcase
import re


def logic(op, *conditions):
    return op + ",(" + ",".join(f"({c})" for c in conditions) + ")"


def keyword_terms(*keywords):
    return tuple("DOMAIN-KEYWORD," + keyword for keyword in keywords)


def scoped_terms(suffix, terms):
    return logic("AND", "DOMAIN-SUFFIX," + suffix, terms[0] if len(terms) == 1 else logic("OR", *terms))


def scoped(suffix, keywords):
    return scoped_terms(suffix, keyword_terms(*keywords))


# 只有完整匹配已审查的源表达式时才使用宽匹配。收窄或修改源规则后重新按端点校验。
WILDCARDS = {
    r"^ocir\.[a-z0-9-]+-\d+\.oci\.oraclecloud\.com$": ("ocir.*.oci.oraclecloud.com",),
    r"(^|\.)(us|eu|asia|nam[0-9]+|eur[0-9]+|asia[0-9]+|[a-z]+-[a-z]+[0-9]+)-storage\.googleapis\.com$":
        ("*-storage.googleapis.com",),
    r"^chatgpt-async-webps-prod-\S+-\d+\.webpubsub\.azure\.com$":
        ("chatgpt-async-webps-prod-?*-[0-9]*.webpubsub.azure.com",),
    r"^console\.[a-z0-9-]+-\d+\.oraclegovcloud\.(com|uk)$":
        ("console.*.oraclegovcloud.com", "console.*.oraclegovcloud.uk"),
}

# ecr 后的分隔符用于排除 Secrets Manager 等名称中含 ecr 的其他服务。
ECR = ("ecr.", "ecr-fips.", "ecr-public.")
S3 = ("amazonaws.com", "amazonaws.eu")
S3_API = ("api.aws", "api.amazonwebservices.eu")
OBJECT_STORAGE = ("objectstorage.",)
COMBINATIONS = {
    r"(^|\.)ecr(-fips|-public)?\.[^.]+-\d+(\.vpce)?\.amazonaws\.com$": (("amazonaws.com",), ECR),
    r"(^|\.)ecr(-fips|-public)?\.[^.]+-\d+\.api\.aws$": (("api.aws",), ECR),
    r"(^|\.)dkr-ecr(-fips)?\.[^.]+-\d+\.on\.aws$": (("on.aws",), ("dkr-ecr.", "dkr-ecr-fips.")),
    r"(^|\.)storage\.[a-z0-9-]+(\.p)?\.rep\.googleapis\.com$": (("rep.googleapis.com",), ("storage.",)),
    r"(^|\.)(swift)?objectstorage\.[a-z0-9-]+-\d+\.(oci\.)?oraclecloud(20)?\.com$":
        (("oraclecloud.com", "oraclecloud20.com"), OBJECT_STORAGE),
    r"(^|\.)(swift)?objectstorage\.[a-z0-9-]+-\d+\.(oci\.)?oraclecloud\.eu$":
        (("oraclecloud.eu",), OBJECT_STORAGE),
    r"(^|\.)(swift)?objectstorage\.[a-z0-9-]+-\d+\.(oci\.)?oraclegovcloud\.(com|uk)$":
        (("oraclegovcloud.com", "oraclegovcloud.uk"), OBJECT_STORAGE),
    r"(^|\.)(swift)?objectstorage\.[a-z0-9-]+-\d+\.(ds\.)?oci\.customer-oci\.com$":
        (("oci.customer-oci.com",), OBJECT_STORAGE),
    r"(^|\.)obs(-private)?\.(dualstack\.)?cn-(north|east|south|southwest|northwest|central)-[0-9]+\.myhuaweicloud\.com$":
        (("myhuaweicloud.com",), ("obs.cn-", "obs.dualstack.cn-", "obs-private.cn-", "obs-private.dualstack.cn-")),
}

# s3 必须是完整标签。裸关键词 s3. 会误命中标识以 s3 结尾的 API Gateway 主机。
S3_LABEL = ("DOMAIN-WILDCARD,s3.*", "DOMAIN-KEYWORD,.s3.")

# 同一分组内按目标后缀合并完整条件，保留通配符和关键词各自的匹配方式。
S3_BRANCHES = {
    r"(^|\.)s3(-fips)?\.(dualstack\.)?[^.]+-\d+(\.vpce)?\.amazonaws\.(com|eu)$":
        (S3, S3_LABEL + keyword_terms("s3-")),
    r"(^|\.)s3-(website-)?[a-z]{2,4}-[a-z0-9-]+-\d+\.amazonaws\.com$":
        (("amazonaws.com",), keyword_terms("s3-")),
    r"(^|\.)s3-website\.[^.]+-\d+\.amazonaws\.(com|eu)$": (S3, keyword_terms("s3-")),
    r"(^|\.)s3-(accesspoint|control|object-lambda|outposts)(-fips)?\.(dualstack\.)?[^.]+-\d+(\.vpce)?\.amazonaws\.(com|eu)$":
        (S3, keyword_terms("s3-")),
    r"(^|\.)s3express(-[a-z0-9-]+)?\.(dualstack\.)?[^.]+-\d+(\.vpce)?\.amazonaws\.(com|eu)$":
        (S3, keyword_terms("s3express")),
    r"(^|\.)s3(tables|vectors|files)(-fips)?\.[^.]+-\d+(\.vpce)?\.amazonaws\.(com|eu)$":
        (S3, keyword_terms("s3tables", "s3vectors", "s3files")),
    r"(^|\.)s3(-(accesspoint|control|object-lambda|outposts))?(-fips)?\.[^.]+-\d+\.api\.(aws|amazonwebservices\.eu)$":
        (S3_API, S3_LABEL + keyword_terms("s3-")),
    r"(^|\.)s3(express[-a-z0-9]*|tables|vectors|files)(-fips)?\.[^.]+-\d+\.api\.(aws|amazonwebservices\.eu)$":
        (S3_API, keyword_terms("s3express", "s3tables", "s3vectors", "s3files")),
}


def s3_terms(pattern):
    """只按已审核的源正则和平台后缀生成 S3 分支条件。"""
    suffixes, terms = S3_BRANCHES[pattern]
    result = dict.fromkeys(suffixes, terms)
    # 仅 amazonaws.com 下限制 s3- 的左边界，避免匹配 ns3- 和 ELB 名称内的 -s3-。
    if "amazonaws.com" in result and "DOMAIN-KEYWORD,s3-" in terms:
        pos = terms.index("DOMAIN-KEYWORD,s3-")
        boundary = ("DOMAIN-WILDCARD,s3-*", "DOMAIN-KEYWORD,.s3-")
        result["amazonaws.com"] = terms[:pos] + boundary + terms[pos + 1:]
    return result


def merged_s3(patterns):
    grouped = defaultdict(dict)
    for pattern in S3_BRANCHES:
        if pattern in patterns:
            for suffix, terms in s3_terms(pattern).items():
                grouped[suffix].update(dict.fromkeys(terms))
    return [scoped_terms(suffix, tuple(terms)) for suffix, terms in grouped.items()]


def pairs(entries):
    """取出允许 Codex 使用的后缀和关键词，位置约束只能由本地生成。"""
    result = set()
    for entry in entries:
        match = re.match(r"AND,\(\(DOMAIN-SUFFIX,([a-z0-9.-]+)\),\(DOMAIN-KEYWORD,([a-z0-9.-]+)\),\(", entry)
        if not match:
            raise ValueError(f"组合规则缺少后缀、关键词或位置限制 {entry}")
        result.add(match.groups())
    return sorted(result)


def guarded(suffix, keyword, hosts):
    # 先检查平台和业务，再检查标签位置。限制每行的分支数，避免单行过长。
    guards = sorted(set(hosts))
    for start in range(0, len(guards), 8):
        terms = ["DOMAIN-WILDCARD," + h for h in guards[start:start + 8]]
        yield logic("AND", "DOMAIN-SUFFIX," + suffix, "DOMAIN-KEYWORD," + keyword,
                    terms[0] if len(terms) == 1 else logic("OR", *terms))


def apidata():
    # 排除前缀中的点、连字符及其他非字母数字字符。
    return logic("AND", "DOMAIN-SUFFIX,googleusercontent.com", "DOMAIN-KEYWORD,-apidata.",
                 "DOMAIN-WILDCARD,?*-apidata.googleusercontent.com",
                 logic("NOT", "DOMAIN-WILDCARD,*[!a-z0-9]*-apidata.googleusercontent.com"))


def region_mask(region):
    # 按官方样本的字母、数字和连字符位置合并，每个字符集只能消耗一位，不能跨点。
    return "".join("[0-9]" if c.isdigit() else "-" if c == "-" else "[a-z]" for c in region)


def compact(body, hosts, children_only):
    """只对明确识别的可变字段收窄字符集，保留其余部分的原始字面值。"""
    if body.endswith(r"\.aliyuncs\.com"):
        return []  # OSS 的公网、内网和双栈可用性需要保留逐地域边界。
    groups = defaultdict(set)
    # 只替换原正则中对应的可变部分，不能把受限地域或固定服务名泛化。
    fields = (
        r"[a-z]{2,4}-[a-z0-9-]+-\d+", r"[^.]+-\d+", r"[a-z0-9-]+-\d+",
        r"[^\.]+", r"[a-z0-9-]+",
    )
    field = next((part for part in fields if part in body), None)
    if field:
        matcher = re.compile(body.replace(field, f"(?P<region>{field})", 1))
    for host in hosts:
        if body.startswith(r"obs(-private)?\.(dualstack\.)?cn-") and body.endswith(r"-[0-9]+\.myhuaweicloud\.com"):
            prefix, _, digits = host.removesuffix(".myhuaweicloud.com").rpartition("-")
            key = prefix.split("cn-")[0] + "cn-"
            guard = prefix + "-" + "[0-9]" * len(digits) + ".myhuaweicloud.com"
            suffix = "myhuaweicloud.com"
        elif body == r"(us|eu|asia|nam[0-9]+|eur[0-9]+|asia[0-9]+|[a-z]+-[a-z]+[0-9]+)-storage\.googleapis\.com":
            key, suffix = "-storage.", "googleapis.com"
            region = host.split("-storage.")[0]
            if re.fullmatch(r"us-[a-z]+[0-9]+", region):
                region = "us-" + region_mask(region[3:])
            guard = region + "-storage." + suffix
        elif field:
            match = matcher.fullmatch(host)
            if not match or not match["region"]:
                return []
            prefix = host[:match.start("region")]
            tail = host[match.end("region"):]
            if not prefix or not tail.startswith(".") or not re.fullmatch(r"[a-z0-9-]+", match["region"]):
                return []
            key, suffix = prefix, tail[1:]
            if body.startswith(r"s3express(-[a-z0-9-]+)?\."):
                service, rest = prefix.split(".", 1)
                key = "s3express"
                zone = re.fullmatch(r"s3express-([a-z]+[0-9]+)-az([0-9]+)", service)
                if zone:
                    prefix = "s3express-" + region_mask(zone[1]) + "-az" + region_mask(zone[2]) + "." + rest
            guard = prefix + region_mask(match["region"]) + tail
        else:
            return []
        # 新的官方端点若不符合归并模板，整条退回逐端点转换，避免丢失原有命中。
        if key not in host or not host.endswith("." + suffix) or not fnmatchcase(host, guard):
            return []
        if not children_only:
            groups[suffix, key].add(guard)
        groups[suffix, key].add("*." + guard)
    return [rule for (suffix, key), guards in sorted(groups.items())
            for rule in guarded(suffix, key, guards)]
