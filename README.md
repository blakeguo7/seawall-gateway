# Seawall 网关

让陌生人也能用 [Seawall](https://github.com/blakeguo7/seawall)：每个用户注册一个账号，填上自己的 API key，就有一个自己的 Seawall，跑在单独的容器里，互相碰不到。

```
浏览器 ──> 网关 ──> 小王的门 ──> 小王的 Seawall ──> 小王的门 ──> 模型厂商、公开的网站
            │  └──> 小李的门 ──> 小李的 Seawall ──> 小李的门 ──> 模型厂商、公开的网站
            ├──> MySQL
            └──> 管家（keeper）──> Docker
```

| 部分 | 做什么 |
| --- | --- |
| 网页（web） | 用户看到的页面：登录、对话、文件、设置。用 React 和 TypeScript 写，由网关提供 |
| 网关（gateway） | 注册、登录、保存 key、限流，再把请求转到用户自己的房间 |
| 管家（keeper） | 开、关、删房间。只有它能控制 Docker，也只有网关能找它 |
| Nginx | 只在服务器上有：站在最前面，负责 HTTPS |
| MySQL | 存账号、邀请码、加密后的 key、每个人的网络设置 |
| 房间（room） | 一个用户的两个容器、一个网络和两个数据卷。Seawall 在里面，门（gate）管进出 |

房间里面是怎么封闭的，见 Seawall 的 [docs/container.md](https://github.com/blakeguo7/seawall/blob/main/docs/container.md)。

---

## 在自己电脑上试

要先打开 Docker。下面的命令都在这个文件夹里执行。

1. 生成配置和随机密码，写进 `.env`（不会提交到 Git）：

   ```bash
   python3 scripts/setup.py --local
   ```

2. 打包 Seawall 的两个镜像。Seawall 项目要放在旁边的 `../Seawall`，还没有的话先执行 `git clone https://github.com/blakeguo7/seawall.git ../Seawall`：

   ```bash
   docker compose --profile images build
   ```

3. 启动：

   ```bash
   docker compose up -d --build --wait
   ```

4. 生成一个邀请码：

   ```bash
   docker compose exec gateway python -m gateway invite
   ```

5. 打开 <http://127.0.0.1:8000>，用邀请码注册，填上自己的 API key，就可以开始用了。

想看每个接口长什么样，可以打开 <http://127.0.0.1:8000/docs>。

`docker compose down` 会停掉网关、管家和 MySQL，数据都留着。它**不会**停掉用户的房间，那些要用下面这条命令：

```bash
docker rm -f $(docker ps -aq --filter label=seawall.room)
```

---

## 放到服务器上

需要一台 Linux 服务器（2 核 8 GB 能同时开 5 个房间），装好 Docker，对外开放 80 和 443 端口。

1. 把两个项目放在一起：

   ```bash
   git clone https://github.com/blakeguo7/seawall.git Seawall
   git clone https://github.com/blakeguo7/seawall-gateway.git
   cd seawall-gateway
   ```

2. 生成配置，`--site` 后面写你的域名。还没有域名的话，写服务器的 IP 也可以：

   ```bash
   python3 scripts/setup.py --site chat.example.com
   ```

3. HTTPS 证书由 Let's Encrypt 免费发。先看它的[条款](https://letsencrypt.org/repository/)，同意的话，在 `.env` 里把 `LETS_ENCRYPT_TERMS=` 改成 `LETS_ENCRYPT_TERMS=agreed`。

4. 打包、启动、生成第一个邀请码：

   ```bash
   docker compose --profile images build
   docker compose up -d --wait
   docker compose exec gateway python -m gateway invite
   ```

注册页上的"使用说明"来自 `notice.md`。**换成你自己的**：里面写了服务器在哪、谁能看到数据、备份留多久，这些是你对用户的承诺。改完执行 `docker compose up -d --force-recreate gateway`。

服务器上比自己电脑上多了一个 Nginx，它站在最前面：负责 HTTPS，自己申请证书，快到期了自己换新的，再把请求转给网关。

**让别人进来之前，还要做完下面三节：隔离和硬盘上限、备份、报警。** 没有硬盘上限的时候，一个用户能占满整块硬盘。

---

## 更强的隔离和硬盘上限

- **gVisor** 给每个用户的容器一个自己的内核。普通容器和服务器共用一个内核，内核要是有漏洞，就可能从容器里跑出来。按[官方步骤](https://gvisor.dev/docs/user_guide/install/)装好 `runsc`，再执行 `sudo runsc install` 和 `sudo systemctl reload docker`。
- **硬盘上限**要求 Docker 的数据放在一块单独的 XFS 硬盘上。加一块空硬盘，然后：

  ```bash
  sudo ops/disk.sh /dev/disk/by-id/google-seawall-data
  ```

两样都准备好以后，在 `.env` 里加上这三行，再执行 `docker compose up -d --wait`：

```
ROOM_RUNTIME=runsc
ROOM_FILES_SIZE=5g
ROOM_STATE_SIZE=1g
```

最后测一遍，它会真的去试能不能跑出来、能不能写爆硬盘：

```bash
sudo SEAWALL_E2E_SERVER=1 python scripts/test_service_e2e.py
```

已经有的用户，硬盘上限不会自动加上，因为上限是在第一次建数据卷的时候定的。

---

## 备份

每天夜里 3:30（北京时间）备份一次：数据库、每个用户的文件和聊天记录。用的是 [restic](https://restic.net)，存之前先加密，每次只传有变化的部分，保留 30 天。每次备份完，程序会取回来对一遍，对不上就算失败。

1. 在 `.env` 里写上 `BACKUP_REPOSITORY`，比如 `gs:my-bucket:/`（Google Cloud Storage）或者一个文件夹。
2. 执行 `sudo ops/install.sh`，它会设好每天的备份和每五分钟一次的检查。

| 想做什么 | 命令 |
| --- | --- |
| 马上备份一次 | `sudo python3 ops/backup.py run` |
| 看有哪些备份 | `sudo python3 ops/backup.py list` |
| 取出来找一个文件 | `sudo python3 ops/backup.py fetch 文件夹` |
| 全部恢复 | `sudo python3 ops/backup.py restore` |

换新服务器的时候，先照上面装好，把旧的 `.env` 复制过去，再执行 `restore`。

**`BACKUP_PASSWORD` 和 `MASTER_KEYS` 要在别的地方另存一份。** 它们只在 `.env` 里，不在备份里。服务器没了，又没有这两样，备份就打不开。

---

## 报警

`ops/watch.py` 每五分钟看一次：硬盘、内存、各个容器、备份、证书。结果在 `/api/status`，正常是 200，有问题是 503，并写出是哪一项。详细的原因看 `journalctl -u seawall-watch`。

邮件由谷歌来发：它每五分钟访问一次这个地址，不正常就给你发邮件。这样连整台服务器都停了的时候，也有人通知你。

在谷歌云上，备份的存储桶、单独的硬盘和报警邮件可以一次设好，在 Cloud Shell 里执行：

```bash
bash ops/google-cloud.sh 项目的ID
```

---

## 有哪些模型

DeepSeek、Qwen、GLM、Claude、OpenAI，写在 `src/gateway/providers.json` 里。用户填自己的 key，费用由厂商直接找用户收。

前三家用的是同一种接口（Chat Completions）。Claude 和 OpenAI 用的是各自的接口，写在 `api` 那一项，因为 OpenAI 的新模型只有在自己的新接口里才能调用工具。

Claude 和 OpenAI 有地区限制：服务器要在它们支持的地区，用的人也要在支持的地区。名单看 [Anthropic](https://www.anthropic.com/legal/supported-regions) 和 [OpenAI](https://developers.openai.com/api/docs/supported-countries) 的官网。

---

## 一条消息是怎么走的

1. `auth.py`：从 Cookie 或者 `Authorization` 里认出是谁。
2. `proxy.py`：检查这个地址在不在允许的名单里，再检查是不是发得太快。
3. `rooms.py`：看他的房间开着没有。没开就看还有没有空位，然后请管家打开。
4. `keeper/rooms.py`：建网络、数据卷和两个容器，等它们都正常了再回答。大约 2 秒。
5. `proxy.py`：把请求转进去，回答一边收到一边传回来。
6. 15 分钟没有请求、没有人在看、也没有任务在跑，`rooms.py` 就把房间关掉。文件和聊天记录都在数据卷里，下次打开还在。

去哪个房间，只看登录的是谁，和请求里写了什么没有关系。所以没有办法在请求里指定别人的房间。

---

## 自动执行和上网，为什么可以放开

默认情况下，助手运行命令不会一条条问，也能访问所有公开的网站。能这样放开，是因为别的地方管住了：

- **它在容器里。** 命令再怎么出错，也只会弄坏这个用户自己的文件。
- **key 不在容器里。** 每个用户的门替 Seawall 加上 key，再转给模型厂商。所以就算恶意网页骗助手去找 key，它也找不到。
- **内网永远不通。** 门会先查出网站的真实地址，是内网地址就拒绝。对外也只开放 443 和 80 端口，不能发邮件，也不能连别人的 SSH。
- **特别危险的命令还是会拒绝**，比如删除整个主目录。

还有一样是管不住的：恶意网页可以骗助手把**工作区里的文件**发出去。有不能外传的文件时，要在设置里换成"只有名单里的网站"。

---

## 复盘的时候按这个顺序看

| 顺序 | 文件 | 看什么 |
| --- | --- | --- |
| 1 | `src/gateway/db.py` | 有哪些表 |
| 2 | `src/gateway/auth.py` | 邀请码怎么保证只用一次，登录怎么记住，怎么防别的网站冒充用户（CSRF） |
| 3 | `src/gateway/security.py` | 密码怎么存，API key 怎么加密 |
| 4 | `src/gateway/own_settings.py` | 保存 key 之前先试一次，用户怎么设置能访问哪些网站 |
| 5 | `src/gateway/rooms.py` | 什么时候开关房间，位置满了怎么办，怎么避免同时开两次 |
| 6 | `src/gateway/proxy.py` | 哪些请求可以转，流式的回答怎么转 |
| 7 | `src/gateway/limits.py` | 限流用的令牌桶（Token Bucket） |
| 8 | `src/keeper/` | 怎么用 Docker 开房间，为什么要和网关分开 |
| 9 | `web/src/stream.ts` | 断网以后怎么接着显示，一句不少也不重复 |
| 10 | `web/src/transcript.ts` | 怎么把一个个事件变成页面上的对话 |
| 11 | `web/src/pages/Chat.tsx`、`Composer.tsx` | 对话和输入框 |
| 12 | `web/src/explain.ts` | 页面上的提示：怎么把厂商的英文报错变成一句中文 |
| 13 | `nginx/nginx.conf.template` | 证书怎么来，请求怎么转，怎么把用户真正的 IP 告诉网关 |
| 14 | `ops/backup.py`、`ops/watch.py` | 数据库正在写的时候怎么备份才不会坏，报警为什么要从外面查 |

---

## 改网页

先让整套服务在 8000 端口跑起来，再执行：

```bash
cd web && npm install && npm run dev
```

打开它给出的地址，改了代码会马上看到。正式的页面在打包镜像的时候生成，用 `docker compose up -d --build` 更新。

网页只能加载网关自己提供的脚本、样式和图片，这是用 CSP（Content-Security-Policy）限制的。助手的回答里如果有别的网站的图片，也只显示成链接。不然有人可以骗助手把工作区里的内容写进图片地址，图片一加载，内容就传出去了。

---

## 接口

错误的格式和 Seawall 一样：`{"error": {"code": "...", "message": "..."}}`。

| 接口 | 作用 |
| --- | --- |
| `POST /api/register` | 注册：`invite`、`username`、`password`（至少 10 位） |
| `POST /api/login` | 登录，之后靠 Cookie。命令行程序可以加 `"token": true`，拿到 token 放进 `Authorization: Bearer` |
| `POST /api/logout` | 退出 |
| `GET /api/me`，`POST /api/me/password` | 我是谁；改密码，同时让别的设备都退出 |
| `DELETE /api/me` | 删除账号，连同容器、文件、聊天记录和 key，不能恢复 |
| `GET /api/notice` | 注册时要同意的使用说明，不用登录 |
| `GET /api/providers` | 可以选哪些模型厂商 |
| `GET /api/status` | 服务器好不好，给外面的监控用，不用登录 |
| `GET`、`PUT`、`DELETE /api/key` | 自己的 key。保存以后只能看到最后 4 位 |
| `POST /api/models` | 这个 key 能用哪些模型，由厂商回答 |
| `GET`、`PUT /api/network` | agent 能访问哪些网站：`mode` 是 `open`（所有公开的网站）或 `list`（只有名单里的），`hosts` 是名单，最多 20 个 |
| `/v1/...` | 会话、消息、事件、审批、文件，和 Seawall 的接口一样，见它的 [docs/server.md](https://github.com/blakeguo7/seawall/blob/main/docs/server.md) |

常见的错误：`no_key`（还没有保存 key）、`busy`（有任务在跑，先不能改设置）、`all_rooms_taken`（位置满了）、`too_many_requests`（太快了）。

---

## 日常操作

```bash
docker compose exec gateway python -m gateway invite --count 3 --days 7 --note "给同学"
```

```bash
docker compose exec gateway python -m gateway block 用户名
```

```bash
docker compose exec gateway python -m gateway set-password 用户名
```

`block` 会马上让这个人退出，`unblock` 可以放回来。看日志用 `docker compose logs -f gateway`。

`.env` 里能改的设置：

| 名字 | 默认 | 作用 |
| --- | --- | --- |
| `MAX_OPEN_ROOMS` | 5 | 最多同时开几个房间 |
| `IDLE_MINUTES` | 15 | 多久没人用就关 |
| `ROOM_CPUS`、`ROOM_MEMORY_MB` | 1、1024 | 每个房间的 CPU 和内存 |
| `SITE`、`CERTIFICATE_PROFILE` | 空、`classic` | 服务器的域名或 IP，和证书的种类。IP 只能用 `shortlived` |
| `ROOM_RUNTIME`、`ROOM_FILES_SIZE`、`ROOM_STATE_SIZE` | 空 | gVisor 和硬盘上限，只有准备好的 Linux 服务器才能用 |

每分钟能发多少次请求这类设置在 `src/gateway/config.py`。

**`MASTER_KEYS` 一定要单独备份。** 丢了它，数据库里的 key 就再也解不开。它和数据库的备份也不要放在一起，两样都拿到的人能看到所有 key。

---

## 测试

```bash
scripts/test.sh
```

每组测试会自己启动一个临时的 MySQL，房间用假的代替；网页的测试也在里面。大约半分钟。

```bash
.venv/bin/python scripts/test_service_e2e.py
```

用真的容器启动整套服务，开两个账号互相试探，再把用过的东西都删掉。大约一分钟，不需要 API key，也不会碰到正在运行的服务。

第一次测试之前，要先装好依赖：`uv sync`，还有 `cd web && npm install`。

---

## 现在还做不到的

- **网页上不能删除文件**，可以让助手删。
- **审批的时候看不到要写的内容**，只能看到文件名。写完以后可以下载来看。
- **只能跑一个网关。** 限流的次数和谁的房间开着，都记在它的内存里。要跑好几个，就得把这些放进 Redis。
- **能控制这台服务器的人看得到 key。** 它在门的容器里是明文的，不然没办法用。
- **用户的 agent 从你的服务器上网。** 有人拿它做坏事，投诉会找到你，所以邀请码只发给信得过的人。
- **忘记密码要找你。** 没有邮箱，只能由你用 `set-password` 重设。

---

## 许可证

MIT，见 [LICENSE](LICENSE)。
