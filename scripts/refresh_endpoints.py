"""从云厂商的端点表和 SDK 更新本地快照。提交钩子只使用已审核的快照。"""

import html
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit


CATALOG = Path(__file__).resolve().parents[1] / "data/cloud-endpoints.json"
AWS = "https://docs.aws.amazon.com/"
S3 = AWS + "AmazonS3/latest/userguide/"
SDK = "https://raw.githubusercontent.com/boto/botocore/develop/botocore/data/"
OCI = "https://docs.oracle.com/en-us/iaas/"
OCR = "https://container-registry.oracle.com/ords/ocr/ba/os/oraclelinux"


def download(url):
    # Oracle 镜像页重定向时需要沿用当前请求的会话。
    return subprocess.check_output([
        "curl", "-fsSL", "--proto", "=https", "--max-time", "60", "--retry", "2",
        *(["--cookie", ""] if url == OCR else []), url,
    ]).decode()


def tables(page, header):
    def text(cell):
        return " ".join(html.unescape(re.sub("<[^>]*>", " ", cell)).split())

    result = []
    for table in re.findall(r"<table\b.*?</table>", page, re.I | re.S):
        rows = [
            [text(cell) for cell in re.findall(r"<t[hd]\b[^>]*>(.*?)</t[hd]>", row, re.I | re.S)]
            for row in re.findall(r"<tr\b.*?</tr>", table, re.I | re.S)
        ]
        if rows and rows[0][:len(header)] == header:
            result.append(rows[1:])
    if not result or not all(result):
        raise ValueError(f"未找到非空端点表 {header}")
    return result


def snapshot(listed, derived):
    return {"listed": sorted(listed), "derived": sorted(derived - listed)}


def aws(get):
    def endpoints(url):
        return tables(get(AWS + url), ["Region Name", "Region", "Endpoint"])

    general, tables_s3, access, control, website = endpoints("general/latest/gr/s3.html")
    vectors, = endpoints("AmazonS3/latest/userguide/s3-vectors-regions-quotas.html")
    ecr, = endpoints("general/latest/gr/ecr.html")
    public, = endpoints("general/latest/gr/ecr-public.html")
    standard = [general, tables_s3, access, control, website, vectors, ecr, public]
    listed = {host for rows in standard for row in rows for host in row[2].split()
              if host.startswith(("s3", "ecr", "dkr")) and not host.endswith(".aws.com")}
    legacy = get("https://raw.githubusercontent.com/aws/aws-sdk-java/master/"
                 "aws-java-sdk-s3/src/main/java/com/amazonaws/services/s3/model/Region.java")
    listed.update(re.findall(r"\bs3-[a-z0-9-]+\.amazonaws\.com\b", legacy))
    express, = tables(get(S3 + "s3-express-Regions-and-Zones.html"),
                      ["Region name", "Region", "Availability Zone IDs"])
    listed.update(host for row in express for cell in row[3:5] for host in cell.split())

    # 区域和 DNS 后缀按分区关联，不把商业区与欧洲主权云交叉组合。
    partitions = json.loads(get(SDK + "endpoints.json"))["partitions"]
    regions = {region: part["dnsSuffix"] for part in partitions
               if part["partition"] in {"aws", "aws-us-gov", "aws-eusc"} for region in part["regions"]}
    outposts = {row["attributes"]["aws:region"] for row in
                json.loads(get("https://api.regional-table.region-services.aws.a2z.com/index.json"))["prices"]
                if row["attributes"]["aws:serviceName"] == "Amazon S3 on Outposts"}
    dual = {part["outputs"]["dnsSuffix"]: part["outputs"]["dualStackDnsSuffix"]
            for part in json.loads(get(SDK + "partitions.json"))["partitions"]}
    derived = set()

    def regional(service, codes, suffix="amazonaws.com"):
        derived.update(f"{service}.{code}.{suffix}" for code in codes)

    def codes(rows):
        return {r[1] for r in rows}

    # 仅使用 SDK 明确给出的服务模板。模板存在不代表某个账号在该区域能使用服务。
    for model, service, locations in [
        ("s3/2006-03-01", "s3-object-lambda", codes(general)),
        ("s3control/2018-08-20", "s3-outposts", outposts),
        ("s3tables/2018-05-10", "s3tables", codes(tables_s3)),
        ("s3vectors/2025-07-15", "s3vectors", codes(vectors)),
        ("s3files/2025-05-05", "s3files", codes(general)),
    ]:
        model_data = get(f"{SDK}{model}/endpoint-rule-set-1.json")
        found = re.findall(r'https://(' + service + r'(?:-fips)?)\.\{Region\}\.'
                           r'\{[pP]artitionResult#(dnsSuffix|dualStackDnsSuffix)\}', model_data)
        if not found or not locations:
            raise ValueError(f"官方 SDK 缺少端点模板或区域 {service}")
        for prefix, kind in set(found):
            for region in locations:
                suffix = regions[region]
                regional(prefix, [region], dual[suffix] if kind == "dualStackDnsSuffix" else suffix)

    # https://docs.aws.amazon.com/AmazonS3/latest/userguide/VirtualHosting.html
    # https://docs.aws.amazon.com/AmazonS3/latest/userguide/privatelink-interface-endpoints.html
    # https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-tables-VPC.html
    # https://docs.aws.amazon.com/AmazonS3/latest/userguide/s3-vectors-privatelink.html
    # https://docs.aws.amazon.com/AmazonECR/latest/userguide/vpc-endpoints.html
    for host in listed:
        if re.fullmatch(r"(s3|s3-fips|ecr|ecr-fips|s3tables)\.[\w-]+\.amazonaws\.com", host):
            derived.add(host.replace(".amazonaws.com", ".vpce.amazonaws.com"))
    regional("s3vectors", {r[1] for r in vectors if regions[r[1]] == "amazonaws.com"}, "vpce.amazonaws.com")
    for region, suffix in regions.items():
        if suffix == "amazonaws.eu":
            for prefix in ("s3", "s3.dualstack", "s3-control", "s3-control.dualstack"):
                regional(prefix, [region], suffix)
    return snapshot(listed, derived)


def oracle(get):
    index = json.loads(get(OCI + "api/specs/index.json"))
    listed = {urlsplit(url).hostname for url in index["container-registry"]["endpoints"]}
    # registry 是管理 API。只收录 Docker 拉取和推送使用的仓库及其别名。
    registry = get(OCI + "Content/Registry/Concepts/registryprerequisites.htm")
    aliases = re.findall(r"https://([a-z0-9-]+\.ocir\.io)\b", registry)
    mirrors = re.findall(r'<option value="(container-registry-[a-z0-9-]+\.oracle\.com)"', get(OCR))
    if not aliases or not mirrors:
        raise ValueError("Oracle 镜像仓库别名或区域镜像清单为空")
    listed.update(aliases)
    listed.update(mirrors)
    listed.add("container-registry.oracle.com")
    for url in index["objectstorage"]["endpoints"]:
        match = re.search(r"(?:swift)?objectstorage\.[a-z0-9.-]+", url)
        if match:
            listed.add(match[0])
    for page in ("gov-cloud/govfedramp", "gov-cloud/govfeddod",
                 "uk-sovereign-cloud/home", "uk-sovereign-cloud/api-endpoints"):
        document = get(OCI + "Content/" + page + ".htm")
        hosts = re.findall(r"https://((?:console|(?:swift)?objectstorage)\.[a-z0-9-]+\.oraclegovcloud\.(?:uk|com))",
                           document)
        if not hosts:
            raise ValueError(f"政府云端点表为空 {page}")
        listed.update(hosts)
        listed.update(re.findall(r"\bocir\.[a-z0-9-]+\.oci\.oraclegovcloud\.(?:uk|com)\b", document))

    # https://docs.oracle.com/en-us/iaas/Content/Object/Concepts/dedicatedendpoints.htm
    # https://docs.oracle.com/en-us/iaas/Content/Object/Concepts/use-ipv6-urls.htm
    # https://raw.githubusercontent.com/oracle/oci-python-sdk/master/src/oci/object_storage/object_storage_client.py
    # https://raw.githubusercontent.com/oracle/oci-python-sdk/master/src/oci/regions_definitions.py
    eu, = tables(get(OCI + "Content/sovereign-cloud/eu-sovereign-cloud.htm"), ["Region Name", "Region Identifier"])
    derived = {f"objectstorage.{row[1]}.oraclecloud.eu" for row in eu}
    derived.update(f"ocir.{row[1]}.oci.oraclecloud.eu" for row in eu)
    for host in listed:
        if host.startswith("objectstorage.") and host.endswith(".oraclecloud.com"):
            derived.add("swift" + host)
        if host.startswith("objectstorage.") and host.endswith(".oci.customer-oci.com"):
            derived.add("swift" + host)
    return snapshot(listed, derived)


def google(get):
    # https://docs.cloud.google.com/storage/docs/locational-endpoints
    # https://docs.cloud.google.com/storage/docs/regional-endpoints
    # https://docs.cloud.google.com/docs/security/compliance/endpoints
    api = json.loads(get("https://storage.googleapis.com/$discovery/rest?version=v1"))
    listed = {urlsplit(e["endpointUrl"]).hostname for e in api["endpoints"]}
    locations, = tables(get("https://docs.cloud.google.com/storage/docs/locations"),
                        ["Geographic Area", "Region Name"])
    regions = {row[1].split()[0].lower() for row in locations if row[1]}
    regions.update(e["location"] for e in api["endpoints"])
    derived = {f"storage.{region}.{prefix}rep.googleapis.com" for region in regions for prefix in ("", "p.")}
    locational = {"us", "nam4"} | {r for r in regions if r.startswith("us-")}
    derived.update(f"{region}-storage.googleapis.com" for region in locational)
    return snapshot(listed, derived)


def alibaba(get):
    url = "https://www.alibabacloud.com/help/en/oss/user-guide/regions-and-endpoints"
    listed, derived = set(), set()
    for rows in tables(get(url), ["Region", "Region ID", "Public endpoint", "Internal endpoint"]):
        for row in rows:
            region = row[1]
            if region.startswith("cn-") and region != "cn-hongkong":
                continue
            if row[2] != f"oss-{region}.aliyuncs.com":
                raise ValueError(f"无法核对 OSS 公网端点 {row[2]}")
            listed.add(row[2])
            if row[4] == f"{region}.oss.aliyuncs.com":
                listed.add(row[4])
            # https://www.alibabacloud.com/help/en/oss/developer-reference/getaccesspoint
            derived.add(f"oss-{region}.oss-accesspoint.aliyuncs.com")
    return snapshot(listed, derived)


def huawei():
    # 官方表 3 人工核对。cn-south-4 双栈须另行确认，专线按文档模板推导。
    # https://support.huaweicloud.com/usermanual-obs/obs_41_0003.html
    regions = "cn-north-4 cn-north-9 cn-north-12 cn-east-3 cn-east-5 cn-east-4 cn-south-1 cn-south-4 cn-southwest-2".split()
    listed = {f"obs.{r}.myhuaweicloud.com" for r in regions}
    listed.update(f"obs.dualstack.{r}.myhuaweicloud.com" for r in regions if r != "cn-south-4")
    return snapshot(listed, {f"obs-private.{r}.myhuaweicloud.com" for r in regions})


def collect(get):
    return {"aws": aws(get), "oracle": oracle(get), "google": google(get),
            "alibaba": alibaba(get), "huawei": huawei()}


if __name__ == "__main__":
    catalog = collect(download)
    CATALOG.parent.mkdir(exist_ok=True)
    CATALOG.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
