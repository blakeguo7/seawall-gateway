# Seawall 网关

让陌生人也能用 [Seawall](https://github.com/blakeguo7/seawall)：每个用户注册一个账号，填上自己的 API key，就有一个自己的 Seawall，跑在单独的容器里，互相碰不到。

```
浏览器 ──> 网关 ──> 小王的门 ──> 小王的 Seawall ──> 小王的门 ──> DeepSeek / Qwen / GLM
            │  └──> 小李的门 ──> 小李的 Seawall ──> 小李的门 ──> DeepSeek / Qwen / GLM
            ├──> MySQL
            └──> 管家（keeper）──> Docker
```

| 部分 | 做什么 |
| --- | --- |
| 网关（gateway） | 注册、登录、保存 key、限流，再把请求转到用户自己的房间 |
| 管家（keeper） | 开、关、删房间。只有它能控制 Docker，也只有网关能找它 |
| MySQL | 存账号、邀请码、加密后的 key、用户添加的网站 |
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

5. 打开 <http://127.0.0.1:8000/docs>，依次试 `register`、`login`、`PUT /api/key`。网页还没有做，先用这个页面代替。

`docker compose down` 会停掉网关、管家和 MySQL，数据都留着。它**不会**停掉用户的房间，那些要用下面这条命令：

```bash
docker rm -f $(docker ps -aq --filter label=seawall.room)
```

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

## 复盘的时候按这个顺序看

| 顺序 | 文件 | 看什么 |
| --- | --- | --- |
| 1 | `src/gateway/db.py` | 有哪些表 |
| 2 | `src/gateway/auth.py` | 邀请码怎么保证只用一次，登录怎么记住，怎么防别的网站冒充用户（CSRF） |
| 3 | `src/gateway/security.py` | 密码怎么存，API key 怎么加密 |
| 4 | `src/gateway/own_settings.py` | 保存 key 之前先试一次，用户怎么添加网站 |
| 5 | `src/gateway/rooms.py` | 什么时候开关房间，位置满了怎么办，怎么避免同时开两次 |
| 6 | `src/gateway/proxy.py` | 哪些请求可以转，流式的回答怎么转 |
| 7 | `src/gateway/limits.py` | 限流用的令牌桶（Token Bucket） |
| 8 | `src/keeper/` | 怎么用 Docker 开房间，为什么要和网关分开 |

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
| `GET /api/providers` | 可以选哪些模型厂商 |
| `GET`、`PUT`、`DELETE /api/key` | 自己的 key。保存以后只能看到最后 4 位 |
| `GET`、`PUT /api/sites` | 允许 agent 访问的其他网站，最多 20 个 |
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
| `ROOM_RUNTIME`、`ROOM_FILES_SIZE`、`ROOM_STATE_SIZE` | 空 | gVisor 和硬盘上限，只有准备好的 Linux 服务器才能用 |

每分钟能发多少次请求这类设置在 `src/gateway/config.py`。

**`MASTER_KEYS` 一定要单独备份。** 丢了它，数据库里的 key 就再也解不开。它和数据库备份也不要放在一起，两样都拿到的人能看到所有 key。

---

## 测试

```bash
scripts/test.sh
```

每组测试会自己启动一个临时的 MySQL，房间用假的代替。大约半分钟。

```bash
.venv/bin/python scripts/test_service_e2e.py
```

用真的容器启动整套服务，开两个账号互相试探，再把用过的东西都删掉。大约一分钟，不需要 API key，也不会碰到正在运行的服务。

第一次测试之前，要先用 `uv sync` 装好依赖。

---

## 现在还做不到的

- **还没有网页**，这是下一个阶段的事。
- **只能跑一个网关。** 限流的次数和谁的房间开着，都记在它的内存里。要跑好几个，就得把这些放进 Redis。
- **登录的次数限制是按 IP 算的。** 前面加了 Nginx 以后，要告诉网关相信它传来的 IP（`FORWARDED_ALLOW_IPS`），不然所有人会被当成同一个 IP。
- **key 在用户自己的容器里是明文的。** 他自己的 agent 看得到，别人看不到。能控制这台服务器的人也看得到。
- **忘记密码要找你。** 没有邮箱，只能由你用 `set-password` 重设。

---

## 许可证

MIT，见 [LICENSE](LICENSE)。
