# 视频 API 请求与任务生命周期

以下 JSON 是 **service-inference 网关请求**，不要混成 Director 卡片的内部参数。基址 `https://model.service-inference.ai`。所有生成/查询使用同一应用 AK：

```http
Authorization: Bearer <APPLICATION_AK>
Content-Type: application/json
```

首先 `GET /v1/models`，从返回的 `data[].id` 确认权限。示例模型不保证每个账号可用；Director 内部 ID 如 `si:doubao-seedance-2-0-260128-max`，远端 `model` 必须去掉 `si:`。

## Seedance

提交 `POST /v2/video/generate`，查询 `GET /v2/video/tasks/<task.id>`。

文生视频示例：

```json
{
  "model":"doubao-seedance-2-0-260128-max",
  "content":[{"type":"text","text":"5秒单镜头。清晨窗边，一只白色陶瓷杯置于木桌中央，热气缓缓升起。镜头从中景平稳推进至近景，柔和侧逆光，杯体形状保持一致，无文字与水印，不出现人物。"}],
  "duration":5,
  "resolution":"720p",
  "ratio":"16:9",
  "generate_audio":false
}
```

多元素参考替换 `content` 为（URL 占位符必须换成已确认的真实文件直链）：

```json
[
  {"type":"text","text":"以 @Image1 的人物外观为准，采用 @Image2 的场景布局，参考 @Video1 的缓慢横移镜头，不复制其中人物。5秒内人物从画面左侧走到桌边停下，服装与面部保持一致。"},
  {"type":"image_url","image_url":{"url":"https://assets.example.com/person.png"},"role":"reference_image"},
  {"type":"image_url","image_url":{"url":"https://assets.example.com/room.png"},"role":"reference_image"},
  {"type":"video_url","video_url":{"url":"https://assets.example.com/camera.mp4"},"role":"reference_video"}
]
```

音频项结构 `{"type":"audio_url","audio_url":{"url":"<URL>"},"role":"reference_audio"}`。不要只在文字中提声音却漏传音频项；文本指代的具体音频标记须按该模型最新提示词约定核对，Director 已明确提供的 Seedance 标记是 `@Image1`、`@Video1`。

首尾帧模式使用 text + `role: first_frame` 的 image_url，尾帧可加 `role: last_frame` 的 image_url；首帧必填。这与 `reference_image` 的身份/风格参考不同，不要无意混合。

Director 接入豆包和 Dreamina 的 2.0 Max、Fast Max、Mini Max、2.5 Max，以及 Dreamina 2.5 Flash。具体模型 ID 和分辨率见仓库注册表。2.0 支持 4–15 秒，2.5 支持 4–30 秒。2.5 Max 的多元素参考上限为 50 项（30 图、10 视频、10 音频），2.5 Flash 为 20 项（10 图、5 视频、5 音频）。2.0 系列的工作台上限为 12 项，视频和音频各最多 3 段。请求以服务端校验为准。 [火山方舟 Seedance 2.5 文档](https://docs.volcengine.com/docs/ark/seedance-2-5?lang=zh)

### Seedance 2.5 Max 样片

在视频卡片勾选「样片模式 · 480p」。网关的 `POST /v2/video/generate` 仍使用普通视频输入，并发送 `draft: true`、`resolution: "480p"`。样片完成后可选择 1080p 或 4K，再用同一模型和应用 AK 提交。转成片请求的 `content` 只传 `{"type":"draft_task","draft_task":{"id":"<样片 task.id>"}}`，提示词、素材、时长、画幅和音频由服务端继承。

Dreamina 2.5 Max 的 TokenMart 实测确认 480p 样片可转为 4K。任务响应提供 `created_at`，实测没有单独的样片截止时间字段。`execution_expires_after` 表示待执行任务的超时上限。Director 根据官方规则从创建时间计算有效期并拦截到期任务。 [BytePlus 有效期](https://docs.byteplus.com/en/docs/modelark/video-generation-tutorial?redirect=1) · [任务字段](https://docs.byteplus.com/en/docs/modelark/list-video-generation-tasks-api)

## MiniMax H3

提交 `POST /v1/video/generate`，查询 `GET /v1/video/tasks/<task.id>`。这个网关的接口不能直接替换成 MiniMax 官方原生接口。

```json
{
  "model":"minimax-h3",
  "content":[
    {"type":"text","text":"以 <Picture 1> 为主持人的人物与服装参考，<Audio 1> 只提供音色参考，不照读原音频。8秒固定中景，主持人看向镜头，轻轻举起手中的杯子并说：‘早上好，今天我们一起做一杯咖啡。’动作自然，背景安静，无背景音乐。"},
    {"type":"image_url","image_url":{"url":"https://assets.example.com/presenter.png"},"role":"reference_image"},
    {"type":"audio_url","audio_url":{"url":"https://assets.example.com/voice.wav"},"role":"reference_audio"}
  ],
  "duration":8,
  "resolution":"768P",
  "ratio":"16:9"
}
```

工作台接入时长 4–15 秒、768P/2K；图片最多 9、视频最多 3、音频最多 3、混合最多 12。音频必须伴随图片或视频，并选择多元素参考模式。H3 使用 `<Picture 1>` / `<Video 1>` / `<Audio 1>`，不要沿用 Seedance 的 `@Image1`。Director 不给 H3 发送 Seedance 专用的 `generate_audio`。视频/音频时长、编码和文件大小还需按上游限制检查。

## 阿里云视频 aliyun-video

用具有 `aliyun-video` 权限的 TokenMart 应用 AK 调用。先通过 `GET /v1/models` 核对模型 ID 和费率。Director 在桌面和线上按所选 AK 的实际可用型号展示。

| 模型 ID | 输入与用途 | 分辨率与时长 |
| --- | --- | --- |
| `happywan`、`happywan-prime` | 文生视频、首帧或尾帧、图/视频/音频参考、编辑和延长 | 480p、720p、1080p，2–45 秒或智能时长 |
| `happyhorse-1.0-t2v`、`happyhorse-1.1-t2v` | 文生视频 | 1.0 支持 720p / 1080p，1.1 增加 480p，3–15 秒 |
| `happyhorse-1.0-i2v`、`happyhorse-1.1-i2v` | 一张首帧图片，输出画幅随首帧 | 同版本文生视频 |
| `happyhorse-1.0-r2v`、`happyhorse-1.1-r2v` | 1–9 张参考图，用 `[Image 1]` 等标记引用 | 同版本文生视频 |
| `happyhorse-1.0-video-edit` | 一段原视频，可加最多 5 张参考图 | 720p / 1080p，随原片，最长 15 秒 |

提交用 `POST /api/v1/services/aigc/video-generation/video-synthesis`，加上请求头 `X-DashScope-Async: enable`。分辨率在 `parameters.resolution` 中使用大写 `P`。HappyWan 多元素参考示例：

```json
{
  "model": "happywan",
  "input": {
    "prompt": "Image 1 中的陶瓷杯置于木桌上，按 Video 1 的速度缓慢推进。",
    "media": [
      {"type": "reference_image", "url": "https://assets.example.com/cup.png"},
      {"type": "reference_video", "url": "https://assets.example.com/camera.mp4"}
    ]
  },
  "parameters": {
    "reference_task_type": "reference",
    "resolution": "720P",
    "ratio": "16:9",
    "duration": 5,
    "audio": false
  }
}
```

- HappyWan 允许首帧、尾帧或两者一起传。使用 `first_frame` / `last_frame`，`reference_task_type` 为 `auto`。多元素参考最多 50 张图、10 段视频和 10 段音频，按类型分别用 `Image 1`、`Video 1`、`Audio 1` 编号。参考视频和音频各自总时长上限为 45 秒。
- HappyWan 编辑或延长时，将原视频作为 `reference_video`，画幅使用 `adaptive`。编辑使用 `reference_task_type: "edit"` 和 `duration: -1`。延长使用 `reference_task_type: "extend"`，在提示词里写明续接方向。
- HappyHorse 首帧使用 `first_frame`，参考图使用 `reference_image`。HappyHorse 编辑的原片类型为 `video`，支持搭配 `reference_image`，由上游决定画幅和时长。
- 保存 `output.task_id`，每约 15 秒用同一应用 AK 请求 `GET /api/v1/tasks/<task_id>`。成功为 `output.task_status: "SUCCEEDED"`，从 `output.video_url` 下载成片。失败、取消或 `UNKNOWN` 均结束轮询。使用返回的 `usage` 记录用量，成片链接应及时转存。

请求字段和素材规格见 [阿里云 HappyWan API](https://help.aliyun.com/zh/model-studio/happywan-video-generation-api-reference) 和 [阿里云 HappyHorse API](https://help.aliyun.com/en/model-studio/happyhorse-api-reference/)。

## Seedance 与 H3 的响应、轮询和恢复

Director 期望提交返回 `{"task":{"id":"...","status":"pending"}}`；此时只是受理，并未生成完成。保存 task.id 后用同一模型对应版本 GET 查询，Seedance 通常每 10 秒、H3 每 15 秒；Director 准备阶段可缩短到每 2 秒。自己实现时设置整体等待期限，到期返回任务 ID 供续查，不重新提交。

- `pending` / `preparing`：等待；其他非终态保留服务商状态。
- `completed`：读取 `task.outputs`，每项可为 URL 字符串或含 `url` 的对象；读取 `task.usage` 或 `task.metadata.usage`。
- `failed`、`cancelled`、`canceled` 或 task.error：终止并保留任务 ID。
- 查询 401/403/404：停止并排查；网络错误、429 和暂时故障可退避重查 GET。
- POST 超时、断网、响应没有合法 ID：受理结果不确定，去控制台核对。不要把通用 HTTP 自动重试套在付费生成 POST 上。

收到 `X-Request-Id` 时保存用于排查。不要把所有 provider 原始错误体不加筛选地打印到日志，部分网关可能回显请求内容或凭据。下载输出时不附带生成 Bearer；下载/保存失败只重试输出阶段。Director 当前未接云端取消，不能将本地停止查询说成远端任务已取消或停止计费。
