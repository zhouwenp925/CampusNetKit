"""Version and trusted release repository."""
import json
import os
import re

from .runtime_paths import get_data_dir

APP_NAME = "CampusNetKit"
APP_VERSION = "1.0.2"
# Fork 发布时改为自己的 GitHub 用户名/仓库名。
GITHUB_REPO = "zhouwenp925/CampusNetKit"

_SEMVER = re.compile(
    r"v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")


def _key(version):
    m = _SEMVER.fullmatch(version.strip())
    if not m:
        raise ValueError("版本号不符合 SemVer 格式")
    pre = m[4]
    fields = []
    for part in pre.split(".") if pre else []:
        if part.isdigit() and len(part)>1 and part.startswith("0"):
            raise ValueError("预发布序号不能带前导零")
        fields.append((0,int(part)) if part.isdigit() else (1,part))
    return (int(m[1]),int(m[2]),int(m[3]),not pre,fields)


def compare_versions(local_ver, remote_ver):
    """Return -1 when an upgrade is available, 0 for equal precedence, else 1."""
    a,b = _key(local_ver),_key(remote_ver)
    return (a>b)-(a<b)


def repository():
    repo = os.environ.get("CAMPUSNETKIT_GITHUB_REPO")
    if not repo:
        try:
            config = json.loads((get_data_dir()/"update_config.json").read_text("utf-8-sig"))
            repo = config.get("github_repo") or config.get("GITHUB_REPO") or GITHUB_REPO
        except FileNotFoundError:
            repo = GITHUB_REPO
        except (OSError, ValueError, AttributeError) as exc:
            raise ValueError("请检查 data/update_config.json 的格式") from exc
    if not isinstance(repo,str) or not re.fullmatch(r"(?:YOUR_GITHUB_USERNAME|[A-Za-z0-9-]+)/[A-Za-z0-9_-][A-Za-z0-9_.-]*",repo):
        raise ValueError("GitHub 仓库地址应为 用户名/仓库名")
    return repo
