# YouTube Diarize - 视频说话人分离转录工具

使用 Google Gemini API 从 YouTube 视频生成带说话人标注的转录文本。

## 功能特点

- ✅ 直接输入 YouTube URL，无需下载视频
- ✅ 自动识别多个说话人 (Speaker Diarization)
- ✅ 尝试推断说话人身份（主持人、嘉宾名字等）
- ✅ 支持中英文及多语言视频
- ✅ 视频分段处理，支持 60-120 分钟长视频
- ✅ 多 API Key 轮换，自动处理限额
- ✅ 使用 yt-dlp 获取准确的视频元数据
- ✅ 输出整洁的 Markdown 格式

## 快速开始

### 1. 安装依赖

```bash
cd youtube-diarize

# 创建虚拟环境
python3 -m venv .venv
source .venv/bin/activate

# 安装 Python 依赖
pip install -r requirements.txt

# 安装 yt-dlp (用于获取视频元数据)
brew install yt-dlp
```

### 2. 配置 API Key

从 [Google AI Studio](https://aistudio.google.com/app/apikey) 获取 API Key。

**推荐：配置多个 Key 以避免限额问题**

```bash
cp .env.example .env
```

编辑 `.env` 文件：
```bash
# 多个 Key 用逗号分隔（推荐）
GOOGLE_API_KEYS=AIzaSyXXX1,AIzaSyXXX2,AIzaSyXXX3

# 或单个 Key
GOOGLE_API_KEY=AIzaSyXXXXXX
```

### 3. 运行

```bash
# 基础用法（默认10分钟分段）
python youtube_transcript.py "https://www.youtube.com/watch?v=VIDEO_ID"

# 指定输出文件
python youtube_transcript.py "https://www.youtube.com/watch?v=VIDEO_ID" -o my_transcript.md

# 指定输出语言
python youtube_transcript.py "https://www.youtube.com/watch?v=VIDEO_ID" -l zh  # 中文
python youtube_transcript.py "https://www.youtube.com/watch?v=VIDEO_ID" -l en  # 英文

# 调整分段时长（5分钟，适合对话密集视频）
python youtube_transcript.py "https://www.youtube.com/watch?v=VIDEO_ID" -s 5

# 手动指定视频时长（跳过自动检测）
python youtube_transcript.py "https://www.youtube.com/watch?v=VIDEO_ID" -d 90

# 使用不同模型
python youtube_transcript.py "https://www.youtube.com/watch?v=VIDEO_ID" --model gemini-2.5-flash
```

## 命令行参数

| 参数 | 说明 | 默认值 |
|------|------|--------|
| `url` | YouTube 视频 URL | (必填) |
| `-o, --output` | 输出文件路径 | `./output/<视频标题>.md` |
| `-l, --language` | 输出语言 (auto/zh/en) | `auto` |
| `-s, --segment-minutes` | 每段视频时长（分钟） | `10` |
| `-d, --duration` | 手动指定视频总时长（分钟） | 自动检测 |
| `--model` | Gemini 模型名称 | `gemini-2.5-flash` |
| `--api-key` | API Key（逗号分隔多个） | 从环境变量读取 |

## 输出示例

```markdown
---
source: https://www.youtube.com/watch?v=xxxxx
generated: 2024-12-25T12:00:00
tool: gemini-youtube-transcript
---

## 视频信息

- **标题**: AI 研究的未来
- **时长**: 90 分钟
- **上传者**: Tech Channel
- **参与者**: 主持人, John Schulman
- **类型**: 访谈

---

## 转录内容

### 📍 00:00 - 10:00

**[主持人]**: 欢迎来到今天的节目，我们非常荣幸邀请到了...

**[John Schulman]**: 谢谢邀请，很高兴来到这里分享...

### 📍 10:00 - 20:00

**[主持人]**: 能否谈谈您在强化学习方面的最新研究？

**[John Schulman]**: 当然。最近我们主要关注的是...
```

## API 限制

| 项目 | 限制 |
|------|------|
| 视频长度 | 最长 2 小时 |
| 每日处理量 | 8 小时视频（每个 Key） |
| 视频类型 | 仅公开视频（非私人/不公开） |
| 免费层 Token | 25万/分钟/模型 |

> 💡 **提示**：配置多个 API Key 可有效规避每分钟 Token 限额

## 常见问题

### Q: 遇到 429 RESOURCE_EXHAUSTED 错误？
A: 这是 API 限额错误。脚本会自动：
1. 轮换到下一个可用 API Key
2. 等待冷却时间后重试
3. 建议配置 3+ 个 API Key

### Q: 说话人识别不准确怎么办？
A: 说话人分离基于音频特征推断，可能需要手动校对。对于经常出现的嘉宾，可以在转录后手动替换 Speaker 1/2 为实际姓名。

### Q: 串话（多人同时说话）如何处理？
A: 脚本会尝试用 `[同时]` 标注串话部分，但访谈节目中通常不太完美，需要人工审阅。

### Q: 处理一个 90 分钟视频需要多久？
A: 大约 5-15 分钟，取决于分段数量和 API 响应速度。

### Q: 视频时长检测不准确？
A: 确保安装了 yt-dlp (`brew install yt-dlp`)，或使用 `-d` 参数手动指定时长。

## License

MIT
