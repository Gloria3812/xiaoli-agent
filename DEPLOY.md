# 部署指南（阿里云轻量应用服务器）

本文按「华东2（上海）轻量 2核2G + Ubuntu 22.04 + Docker」写。
没有域名也可以先用 `http://公网IP:8000` 访问；域名和备案可以之后再加。

## 1. 购买服务器

- 地域：华东2（上海）
- 镜像：Ubuntu 22.04（不要选应用镜像）
- 时长：1 年
- 购买后在控制台「轻量应用服务器 → 实例」里：
  - **重置密码**（root 登录密码），记好；
  - 「防火墙」添加规则：`22`（SSH）、`8000`（小璃）；以后加域名再开 `80`、`443`。

## 2. 连接服务器

控制台点「远程连接 → Workbench」即可，不需要下载 SSH 工具。

## 3. 安装 Docker

```bash
curl -fsSL https://get.docker.com | bash -s docker --mirror Aliyun
systemctl enable --now docker
docker compose version
```

## 4. 获取代码

```bash
cd /root
git clone https://github.com/Gloria3812/xiaoli-agent.git
cd xiaoli-agent
```

如果服务器访问 GitHub 很慢或失败，就在本地把仓库打成 zip，用 Workbench 的「文件上传」传到服务器，然后：

```bash
unzip xiaoli-agent.zip
cd xiaoli-agent
```

## 5. 启动

```bash
docker compose up -d --build
```

首次构建会装依赖，几分钟。完成后访问：

```text
http://服务器公网IP:8000
```

注册第一个账号 → Settings → 功能配置 → 填你自己的 API Key / 模型名。

## 6. 数据持久化

`docker-compose.yml` 已经把这三个目录挂到宿主机：

- `backend/data`：用户、会话、记忆、待办、配置、上传文件；
- `custom-themes`：自定义主题图片；
- `music`：音乐（可选）。

容器重建不会丢数据。备份只需要打包 `backend/data` 和 `custom-themes`：

```bash
tar czf xiaoli-backup-$(date +%F).tar.gz backend/data custom-themes
```

## 7. 迁移你本地的数据（可选）

如果想把本机 `小璃-合并` 里的记忆和会话带上去：

1. **先不要注册账号**；
2. 把本地 `小璃-合并/backend/data/` 里的这些文件/目录（不要带 `users.json`）上传到服务器的 `xiaoli-agent/backend/data/`：
   `sessions.json`、`memory.json`、`todos.json`、`settings.json`、`profile.json`、`persona.json`、`understanding.json`、`emotion.json`、`interest_map.json`、`notifications.json`、`uploads/`
3. 把本地 `小璃-合并/backend/knowledge/` 的内容放到 `xiaoli-agent/backend/data/knowledge/`；
4. 重启容器：`docker compose restart`；
5. 注册的第一个账号会自动继承这些数据。

> `settings.json` 里有你的 API Key 和 SMTP 授权码，上传时注意别发到公开的地方。

## 8. 域名与备案（之后做）

大陆服务器绑定域名**必须完成 ICP 备案**，否则 80/443 会被封。流程：

1. 在阿里云买域名（.com / .top 都可以），完成实名认证；
2. 阿里云控制台 → 备案 → 按提示提交（服务器、域名、身份证、拍照核验）；
3. 审核一般 7～20 天；期间继续用 `IP:8000`；
4. 备案通过后：
   - 域名 A 记录指向服务器公网 IP；
   - 防火墙放行 80、443；
   - 安装 Caddy：

```bash
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt update
sudo apt install -y caddy
```

   - 把仓库里的 `Caddyfile` 复制到 `/etc/caddy/Caddyfile`，把域名换成你的，然后：

```bash
sudo systemctl reload caddy
```

   - 打开 `https://你的域名`，确认证书生效；
   - 在服务器 `backend/.env` 里加一行并重启，让 Cookie 只走 HTTPS：

```bash
echo 'XIAOLI_SECURE_COOKIE=1' >> /home/admin/xiaoli-agent/backend/.env
sudo systemctl restart xiaoli
```

## 9. 注册与登录安全

- **邀请码**：服务器已有账号后，注册默认关闭。在 `backend/.env` 里加：

```bash
echo 'XIAOLI_INVITE_CODE=你自己定的一串邀请码' >> /home/admin/xiaoli-agent/backend/.env
sudo systemctl restart xiaoli
```

  然后把邀请码发给朋友；注册页会多出一个邀请码输入框。想关闭注册就删掉这行或留空并重启。

- 登录失败 10 分钟内超过 5 次会被临时限制；
- Settings → 功能配置 里可以「修改密码」和「退出所有设备」；
- 忘记密码没有邮件找回，需要在服务器上重置（见 `scripts/reset_password.py`，如果没有可让维护者补）。

## 10. 注意

- 公网开放注册意味着陌生人也能注册并占用资源；请配置邀请码，或把 URL 私下发。
- 正式挂域名并上 HTTPS 后，务必设置 `XIAOLI_SECURE_COOKIE=1`。
- 定时资讯/晚安/待办提醒已按用户开启；每个用户需要在「功能配置」里填自己的 SMTP 才能收邮件。
