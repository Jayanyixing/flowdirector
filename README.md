# Flow Director · Google Flow 电影导演

给 Codex 或 Antigravity 一句故事，让它在内置浏览器中操作 Google Flow，完成剧本、分镜、参考图、分镜拍摄、审片和本地剪辑。

> 用 $flowdirector 拍一部 24 秒的横屏短片。小镇被海水淹没那晚，最后一名放映员决定把海倒放。先只做预案，不消耗点数。

[查看完整分镜示例《末场放映》](references/末场放映.json)　·　[导演手册](references/导演手册.md)　·　[侧栏操作](references/侧栏操作.md)

## 安装

这是一个独立的 Agent Skill。选用下方对应的命令，仓库根目录就是技能目录。已有同名文件夹时，先检查原来的版本和本地修改。

**Codex**

```sh
git clone https://github.com/Jayanyixing/flowdirector.git "$HOME/.codex/skills/flowdirector"
```

**Antigravity**

```sh
git clone https://github.com/Jayanyixing/flowdirector.git "$HOME/.gemini/config/skills/flowdirector"
```

打开新对话，在 Codex 输入 `$flowdirector`，或在 Antigravity 输入 `/flowdirector`，后面直接写故事。正式拍摄时可一并给出点数上限、片长和画幅。已有项目可附上链接。

## 运行条件与边界

- 本地脚本需要 macOS 或 Linux、Python 3.9 及以上、FFmpeg 和 FFprobe。剪辑需有 libx264 与 AAC 编码器。
- 在线拍摄需要有浏览器操作能力的宿主、可用的 Google Flow 账户及相应额度。浏览器操作由宿主 Agent 执行。Python 脚本只处理本地文件。
- 点数按 Flow 当次显示的整批报价登记。场记能拦截本地重复预记及超预算请求，无法限制网页或其他设备的操作。遇到登录、异常活动或权限问题时暂停提交并核账。
- 已用测试素材验证本地剪辑、九帧抽查、中文字幕、混音和 4K 输出。云端生成至下载全流程仍需在可用账号上验证。请区分原始画质、云端放大和本地 4K 画布。

## 离线试跑

从仓库根目录执行下列命令。只读示例，不打开浏览器、不产生 Flow 费用。

```sh
python3 scripts/slate.py references/末场放映.json check
python3 scripts/slate.py references/末场放映.json book
python3 scripts/slate.py references/末场放映.json board S03
python3 scripts/slate.py references/末场放映.json prompt S05
```

每部片使用独立工作目录。将自己的剧本和清单保存为 `film.json`，保留原片、各次试拍和账本，另存成片。

| 环节 | 工具与资料 |
|---|---|
| 预检、分镜与预算 | [slate.py](scripts/slate.py) · [场记与续拍](references/场记与续拍.md) |
| 九帧抽查与原声提取 | [review.py](scripts/review.py) · [审片方法](references/场记与续拍.md) |
| 精剪与逐镜回读 | [edit.py](scripts/edit.py) · [剪辑参数](references/剪辑.md) |
| 声音与中文字幕 | [finish.py](scripts/finish.py) · [声音字幕](references/声音字幕.md) |
| 教程与案例 | [中文实战](references/中文实战.md) · [海外实战](references/海外实战.md) · [创作来源](references/创作来源.md) |

本项目为独立制作的技能，与 Google 无隶属关系。
