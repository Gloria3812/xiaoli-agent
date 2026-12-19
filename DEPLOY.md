# 部署指南（阿里云轻量应用服务器）

新装 Docker 服务从第 1 节开始。已有 systemd 服务直接看第 8 节。两种方式均由同机 Caddy 处理外部 HTTPS 请求，小璃后端使用本机 8000 端口。

## 1. 购买服务器

- 地域：华东2（上海）
- 镜像：Ubuntu 22.04（不要选应用镜像）
- 时长：1 年
- 购买后在控制台「轻量应用服务器 → 实例」里：
  - **重置密码**（root 登录密码），记好；
  - SSH 仅允许管理来源，网站启用时放行 TCP 80 和 443。将 TCP 8000 限制在本机。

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

在服务器本机执行 `curl -fsS http://127.0.0.1:8000/api/health` 检查服务。新实例在对外开放前，先通过 SSH 隧道或受限管理网络注册首个账号。首个账号具有共享 API 使用权限。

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

## 8. 通过 Caddy 启用 HTTPS

中国内地实例先在阿里云核对域名实名、实例备案资格与 ICP 备案状态。已有其他接入商备案的域名需核对接入备案。按服务商要求完成备案及首页备案号展示后再对外开放。参考[轻量应用服务器备案流程](https://help.aliyun.com/zh/simple-application-server/user-guide/apply-for-an-icp-filing-for-a-domain-name)和[备案号展示要求](https://help.aliyun.com/zh/icp-filing/basic-icp-service/support/website-to-add-the-record-number-faq)。

### 8.1 准备入口

- 选择一个完整域名，设置 A 记录指向服务器。仅在 IPv6 也能访问时配置 AAAA。
- 确认 TCP 80 和 443 由 Caddy 接管。已有其他网站时先备份并合并站点配置，保留其他域名的配置。
- 按 [Caddy 官方安装说明](https://caddyserver.com/docs/install#debian-ubuntu-raspbian)安装系统服务。仓库 Caddyfile 使用环境变量 XIAOLI_DOMAIN，缺省站点为 localhost。
- 在仓库根目录执行下列命令，先将示例域名替换为实际域名。验证通过后再安装配置。以下命令针对专用实例。

```bash
domain=chat.example.org
sudo env XIAOLI_DOMAIN="$domain" caddy validate --config ./Caddyfile --adapter caddyfile
sudo cp -a /etc/caddy/Caddyfile /etc/caddy/Caddyfile.before-xiaoli
sudo install -m 0644 ./Caddyfile /etc/caddy/Caddyfile
sudo systemctl edit caddy
```

在 Caddy 的 systemd 覆盖文件中填入实际域名，省略协议和路径。

```ini
[Service]
Environment="XIAOLI_DOMAIN=chat.example.org"
```

执行 `sudo systemctl restart caddy` 让进程读取新环境。后续仅更新配置文件时可用 `sudo systemctl reload caddy`。Caddy 自动签发和续期证书，反向代理会即时转发 text/event-stream。参考 [Caddy 自动 HTTPS](https://caddyserver.com/docs/automatic-https) 和 [流式代理](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy#streaming)。

### 8.2 验证并收紧后端入口

```bash
curl -I "http://$domain/"
curl -fsS "https://$domain/api/health"
```

确认 HTTP 跳转到相同域名的 HTTPS 地址，HTTPS 证书校验通过且健康检查返回成功。关闭云防火墙的公网 TCP 8000 入口，再按部署方式设置后端。

- **systemd** 使用 `sudo systemctl cat xiaoli` 核对现有启动命令和工作目录。用 `sudo systemctl edit xiaoli` 写入下方覆盖配置，替换虚拟环境路径，保留现有必需参数。执行 `sudo systemctl restart xiaoli`。
- **Docker Compose** 在仓库根目录的私有 Compose 环境文件中配置 `XIAOLI_SECURE_COOKIE=1`，执行 `docker compose up -d --build`。端口映射已限定在宿主机回环地址。容器内若需按客户端 IP 限流，需配置 Uvicorn 仅信任已核实的代理来源地址。

```ini
[Service]
Environment="XIAOLI_SECURE_COOKIE=1"
ExecStart=
ExecStart=/实际虚拟环境/bin/python -m uvicorn main:app --host 127.0.0.1 --port 8000 --proxy-headers --forwarded-allow-ips=127.0.0.1
```

### 8.3 验收与恢复

1. 在服务器执行 `ss -lnt`，确认 8000 仅监听回环地址。在外部网络重复 HTTPS 健康检查。
2. 在新域名下用测试账号登录，确认 Cookie 带 Secure、HttpOnly、SameSite=Lax。刷新后登录有效，退出后 /api/me 返回 401。原 IP 下的浏览器登录状态和本地偏好需在新域名重新建立。
3. 在手机上确认聊天首段及时到达、回复完整、测试附件上传成功，检查图片、字体、音乐及自定义主题加载。
4. 如果切换失败，检查 `sudo journalctl -u caddy -u xiaoli -n 50`。恢复备份的 Caddyfile 及本次调整前的服务覆盖设置，重启相应服务。排查期间通过本机或 SSH 隧道访问后端，保持公网 8000 关闭。

## 9. 注册与登录

注册开放。首个账号拥有共享 API 权限。后续账号填写正确的邀请码可使用共享 API，留空则需要配置自己的 API Key。邀请码通过后端环境变量 XIAOLI_INVITE_CODE 配置。

- 同一客户端地址和用户名在 10 分钟内累计 5 次登录失败后，后续尝试会被暂时限制。
- 在「设置 → 功能配置」可以修改密码或退出所有设备。忘记密码可使用仓库中的 `scripts/reset_password.py`。
