# 分布式视频转码服务

一个基于 FastAPI + Redis + PostgreSQL + FFmpeg 的分布式视频转码系统，支持 H.264/H.265 编码转换。

## 架构特点

- **分布式架构**: 多个 Worker 节点可以部署在不同机器上，独立消费 Redis 队列中的任务
- **管道流式处理**: FFmpeg 通过 stdin/stdout 管道流式传输，分块读写，彻底避免大文件内存溢出
- **心跳超时机制**: Worker 定期发送心跳，超时任务自动重新入队分配给其他 Worker
- **实时进度**: WebSocket 实时推送转码进度到前端
- **任务控制**: 支持暂停、继续、取消转码任务
- **元数据持久化**: 所有任务信息存储在 PostgreSQL
- **失败重试**: 支持失败任务自动重试，可配置最大重试次数

## 项目结构

```
wb12/
├── shared/              # 共享模块
│   ├── config.py        # 配置管理
│   ├── database.py      # 数据库连接
│   ├── models.py        # ORM 模型
│   ├── schemas.py       # Pydantic 模式
│   └── redis_client.py  # Redis 客户端
├── server/              # FastAPI 服务端（集成监控）
│   └── main.py          # API 入口 + 超时监控
├── worker/              # 转码 Worker
│   ├── main.py          # Worker 入口 + 心跳机制
│   └── transcoder.py    # FFmpeg 封装（管道流式）
├── monitor/             # 独立监控进程（可选）
│   └── main.py          # 超时监控服务
├── frontend/            # 前端界面
│   ├── index.html
│   ├── style.css
│   └── app.js
├── docker-compose.yml   # 基础服务编排
├── requirements.txt     # Python 依赖
└── .env.example         # 环境变量示例
```

## 快速开始

### 1. 启动基础服务

```bash
docker-compose up -d
```

这会启动 PostgreSQL 和 Redis。

### 2. 安装 Python 依赖

```bash
pip install -r requirements.txt
```

### 3. 安装 FFmpeg

确保系统已安装 FFmpeg 并且在 PATH 中，或者在 `.env` 中指定 `FFMPEG_PATH`。

- **Windows**: 从 [ffmpeg.org](https://ffmpeg.org/download.html) 下载
- **macOS**: `brew install ffmpeg`
- **Linux**: `sudo apt install ffmpeg`

### 4. 配置环境变量

```bash
cp .env.example .env
```

根据需要修改 `.env` 中的配置。

### 5. 启动 API 服务

```bash
python -m server.main
```

服务会在 `http://localhost:8000` 启动，前端页面可以通过根路径访问。

> **注意**: API 服务内置了超时监控线程，会自动检测卡住的任务并重新入队。

### 6. 启动 Worker 节点

可以在同一台机器或不同机器上启动多个 Worker：

```bash
# 启动 Worker 1
python -m worker.main --worker-id worker-1

# 启动 Worker 2（另一个终端）
python -m worker.main --worker-id worker-2
```

### 7. 启动独立监控（可选）

如果不想在 API 服务中集成监控，也可以单独启动监控进程：

```bash
python -m monitor.main
```

## API 接口

### 上传视频
```
POST /api/upload
Content-Type: multipart/form-data

参数:
- file: 视频文件
- codec: h264 或 h265 (可选，默认 h264)
```

### 获取任务列表
```
GET /api/tasks?skip=0&limit=100
```

### 获取单个任务
```
GET /api/tasks/{task_id}
```

### 控制任务
```
POST /api/tasks/{task_id}/control
Content-Type: application/json

{
  "action": "pause"  // pause, resume, cancel
}
```

### 删除任务
```
DELETE /api/tasks/{task_id}
```

### WebSocket 实时进度
```
WS /ws/progress
```

## 核心技术点

### 1. 管道流式转码避免内存爆炸

在 [transcoder.py](file:///d:/桌面/wabiaozhu/wb/wb12/worker/transcoder.py#L64-L291) 中：

- **stdin 管道输入**: Python 分块读取源文件，通过 stdin 管道喂给 FFmpeg
- **stdout 管道输出**: FFmpeg 转码后的数据通过 stdout 管道输出，Python 分块写入文件
- **stderr 进度解析**: 进度信息从 stderr 实时读取解析
- **三线程架构**: 三个独立线程分别处理输入、输出和进度解析，互不阻塞
- **分块大小可调**: 默认 64KB 分块，可通过 `CHUNK_SIZE` 配置

这种方式确保无论视频文件多大（10GB+），内存占用始终保持在恒定的低水平。

### 2. 心跳与超时机制

- **Worker 心跳**: 每个 Worker 在处理任务时，每 `HEARTBEAT_INTERVAL`（默认10秒）更新一次 `last_heartbeat` 字段
- **超时检测**: 监控线程每 20 秒扫描一次，发现 `last_heartbeat` 超过 `TASK_TIMEOUT_SECONDS`（默认30秒）的任务，判定为 Worker 崩溃
- **自动重入队**: 超时任务重新放回 Redis 队列，由其他健康的 Worker 接管
- **重试次数限制**: 最多重试 `MAX_RETRY_COUNT`（默认3次），超过则标记为失败

### 3. 分布式任务队列

使用 Redis List 作为队列，`brpop` 实现阻塞式消费。多个 Worker 可以同时监听同一个队列，Redis 保证每个任务只会被一个 Worker 消费。

### 4. 暂停/恢复实现

通过向 FFmpeg 进程发送信号实现：
- `SIGSTOP`: 暂停进程
- `SIGCONT`: 恢复进程

控制指令通过 Redis 键传递，Worker 在转码循环中定期检查。

### 5. 实时进度推送

Worker 将进度信息同时写入：
1. PostgreSQL（持久化）
2. Redis（临时缓存）
3. Redis Pub/Sub（实时推送）

FastAPI 通过 WebSocket 将 Pub/Sub 消息转发给前端。

## 配置项说明

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `DATABASE_URL` | postgresql://... | PostgreSQL 连接串 |
| `REDIS_URL` | redis://... | Redis 连接串 |
| `UPLOAD_DIR` | ./uploads | 上传文件存储目录 |
| `OUTPUT_DIR` | ./outputs | 转码输出目录 |
| `FFMPEG_PATH` | ffmpeg | FFmpeg 可执行文件路径 |
| `HEARTBEAT_INTERVAL` | 10 | Worker 心跳间隔（秒） |
| `TASK_TIMEOUT_SECONDS` | 30 | 任务超时时间（秒） |
| `MAX_RETRY_COUNT` | 3 | 最大重试次数 |
| `CHUNK_SIZE` | 65536 | 文件读写分块大小（字节） |

## 在多台机器上部署

### Worker 节点需要：

1. 安装 Python 依赖
2. 安装 FFmpeg
3. 能够访问 Redis 和 PostgreSQL
4. 能够访问上传的视频文件（使用共享存储如 NFS、NAS 等）

### 配置共享存储：

修改 `.env` 中的 `UPLOAD_DIR` 和 `OUTPUT_DIR` 指向共享存储路径，确保所有 Worker 和 API 服务都能访问。

## 故障恢复

- **Worker 崩溃**: 超时监控自动检测，任务重新入队分配给其他 Worker
- **API 服务重启**: 内置监控线程随服务自动启动
- **Redis 重启**: 队列中的任务不会丢失（Redis 持久化开启时）
- **PostgreSQL 重启**: 任务元数据安全，不影响正在转码的任务
- **监控失败**: 可部署多个独立监控进程，也可在 API 服务中内置

## 生产环境建议

1. 使用 Gunicorn + Uvicorn 部署 FastAPI
2. 配置 Nginx 作为反向代理，处理大文件上传
3. 使用 supervisor 或 systemd 管理 Worker 和监控进程
4. 配置 PostgreSQL 主从复制
5. 添加监控和告警（Prometheus + Grafana）
6. 考虑使用对象存储（如 S3）替代本地文件系统
7. 根据机器性能调整 FFmpeg 的 preset 和 CRF 参数
8. 生产环境建议将 `TASK_TIMEOUT_SECONDS` 设置为 60 秒以上
