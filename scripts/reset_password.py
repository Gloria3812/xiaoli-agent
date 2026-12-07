"""在服务器上重置某个用户的密码（适用于忘记密码）。

用法（在仓库根目录）：
    python3 scripts/reset_password.py <用户名>

会提示输入新密码（不回显）；重置后该用户所有登录设备会下线。
"""

import getpass
import hashlib
import json
import secrets
import sys
from pathlib import Path

auth_file = Path(__file__).resolve().parent.parent / "backend" / "data" / "users.json"
if not auth_file.exists():
    print("找不到", auth_file)
    sys.exit(1)

data = json.loads(auth_file.read_text(encoding="utf-8"))
name = sys.argv[1].strip() if len(sys.argv) > 1 else input("用户名: ").strip()

for uid, user in data.get("users", {}).items():
    if user.get("username") != name:
        continue
    new = getpass.getpass("新密码: ")
    if len(new) < 4:
        print("密码至少 4 位")
        sys.exit(1)
    salt = secrets.token_hex(16)
    user["salt"] = salt
    user["hash"] = hashlib.pbkdf2_hmac(
        "sha256", new.encode("utf-8"), bytes.fromhex(salt), 200_000
    ).hex()
    data["tokens"] = {
        t: v for t, v in data.get("tokens", {}).items() if v.get("uid") != uid
    }
    auth_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已重置 {name} 的密码，所有设备已下线")
    break
else:
    print("用户不存在:", name)
