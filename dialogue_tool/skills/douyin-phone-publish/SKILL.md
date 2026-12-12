---
name: douyin-phone-publish
description: 在工作台的技能大全中，通过效卫核对每台已绑定 iPhone 的待发视频与抖音账号，待用户确认后按计划立即公开、存草稿或定时发布，并逐台核验。
---

# 抖音手机发布

从工作台「发布中心 → 已传待发布」点选一条预检，或用「技能大全 → 抖音发布」快速预检最近的分发。工作台按本次指定的分发记录逐台锁定成片，点选的作品可能来自旧批次，须通过 USB 核验。读取每台的 `target`，用其中的成片名、USB 文件名和 SHA-256 核对实际相册素材。旧草稿或上次发布页可能还停在别的片，选片以本批目标和实际图库核对结果为准。

分发和发布共用工作台的全局发布台账。用视频 SHA-256 识别同一文件，用工作台记录的 `sourceSha256` 识别可靠对应到同一源视频的重导版本。任意账号已经核实公开或已成功定时的成片跳过后续分发和发布。已核验存入草稿箱的成片可以继续修改和公开发布。处于上传中、审核中或提交结果待核查的成片仍可分发，暂停新的发布提交，先核实原账号结果。

## 1. 核对视频和账号

1. 首轮如果附带后端 USB 核验后的两张参考帧和精确秒数，跳至第 3 项，直接调用 `phone_open(app="douyin")`。以两帧、精确时长和已核验的 USB 文件名为选片依据。
2. 首轮缺少上述证据时，保留系统照片核验流程。在「照片 → 图库」定位本批目标，核对封面和时长，再通过详情页读取相册文件名，通过 USB 核对原片 SHA-256。相册有其他旧片时仍可核对本批目标。目标缺失、无法唯一定位或哈希不符时记为阻塞，留待重新核对。只有工作台没有分发历史时，才使用图库中唯一能核实身份的可见视频。Panda Helper 导入名可能显示为 `tempVideo_…`，而 USB 使用 `IMG_…`。DCIM 也可能列出「最近删除」中仍存在的文件。以与当前图库目标画面及时长实际对应、且通过哈希校验的候选为准。
3. 通过台账查重后，打开抖音，从「我」核对当前账号名称和抖音号，记下发布前的作品列表。如果账号与用户指定的不符，报告该手机阻塞。对于台账之外疑似手动发布的作品，核对账号作品并说明证据与不确定性。单凭相同封面不足以确认重复。点击底部「＋」进入「相册」，按后端参考帧或系统照片回退路径的核验结果勾选唯一目标。在还显示唯一已选视频、缩略图和时长的选片页停下，等用户确认后再点「下一步」。
4. 报告逐台核对结果，包括手机、账号、文件名、时长、来源、适用的发布方式与可见范围。本批未给该手机指定唯一成片、分发尚未核验、设备离线或账号和目标无法确认时，列出具体阻塞。同一份成片分发给两台手机时，只有首个完成核对的目标可进入待确认发布，另一台说明本批重复。

## 2. 等待用户确认本次清单

逐台列出账号、USB 文件名、时长、来源、AI 声明，以及 `publish_plan` 中的标题、正文、全部话题、方式和定时时间。预检只到选片页。用户确认本次清单后，才可继续。

## 3. 确认后填写并提交

1. 调用 `phone_screen()` 获取截图与 observation_id，用 `phone_resume_prepared` 复核原选片页。按最新截图用 `phone_gesture` 点选片页和预览页的两次「下一步」，进入最终发布页。保留默认封面与原声。计划为空时沿用立即公开、文案留空的流程。
2. 用当前截图定位标题、正文和话题，依次调用 `phone_input_text(observation_id, text, x, y)`。点击标题或描述后，抖音会打开全屏文本编辑页，左上是「完成」，右上是红色「发布」。只输入用户确认过的原文，长字段从头按顺序分段，每段最多 45 字。插入后保持光标在已输入内容末尾，逐个录入话题并核对标签。每次输入后重新 `phone_screen()`，用 `phone_text_echo(observation_id, visible)` 如实报告文字是否完整回显。首次未回显时，再截图检查；文字已完整出现就用新截图补报 `visible=true`，仍未写入才重新定位并重试该段一次。连续两次未写入即停止，报告「文本框未写入预期文案，请检查手机是否切换为苹果自带输入法」。部分写入或重复粘贴且无法还原时记录 blocked。填完标题和正文、话题后先点左上「完成」，回主发布页核对设置。
3. 有生成证据时，设置「添加自主声明 → 内容由 AI 生成」并核对回显。public 核对「公开 · 所有人可见」。scheduled 在主发布页下滑，进入「高级设置」，滑到最底部点「定时发布」，选择计划的日期和分钟，返回主发布页复核时间与公开范围。缺少所需设置、文字或时间回显时停止并说明阻塞。
4. 收起键盘，在主发布页截图核对全部字段、封面和底栏入口。使用同一账号、USB 文件名、哈希与当前截图编号调用 `phone_record(status="armed", ...)`。有计划时在 observed_plan 中逐项填写读到的 title、caption、hashtags、publish_mode、schedule_at。再取新截图，按模式调用一次 `phone_submit`。public 与 scheduled 点右下「发作品」。draft 在旧版底栏直接点「存草稿」。新版底栏左下角显示「分享」时，先用 `phone_gesture(observation_id, kind="open_share", x, y)` 打开半屏面板，重新截图核对顶部封面和文案，再用这张截图调用 `phone_submit` 点第二排的「存草稿」。
5. 提交后重新截图。public 通过同一账号作品列表、顺序与封面核实后登记 published，上传或审核中登记 reviewing。draft 打开草稿箱、核实刚保存的视频后登记 draft_saved。scheduled 在定时作品列表或成功提示核实目标与时间后登记 scheduled。将画面证据写进 detail 并绑定截图。结果不明时保留待核查，避免重复点击。

手机原片清理由用户单独启动「技能大全 → 清理已发布原片」。

## 预检工具

工作台将每轮工具绑定到一台手机。`phone_open(app)` 打开 photos 或 douyin。`phone_screen()` 读取实况截图与 observation_id。`phone_gesture(observation_id, kind, x, y)` 使用 0–100 的百分比坐标。每次触控前重新观察页面。

系统照片回退路径使用 `phone_verify_media(filename)`。若返回 needs_visual_match，对照参考画面与精确时长，只有唯一匹配时才调用 `phone_verify_media(filename, dcim_filename)`。停在显示唯一勾选项的抖音选片页，用最新截图调用 `phone_record(status, detail, account, video, media_sha256, observation_id)` 登记 ready。video 填已通过 USB 回读的文件名，account 填实际昵称和抖音号，detail 写明时长和缩略图特征。无法可靠确认时登记 blocked。

## 独立运行回退

从对话视频工作台项目根目录使用 `.venv\Scripts\python.exe`。用 `dialogue_tool.settings.settings()` 读取工作台配置，以相同的 `data` 创建 `dialogue_tool.douyin_publish.DouyinPublish`，并读取已绑定手机和发布台账。使用 `dialogue_tool.douyin_agent.run_batch` 执行两段流程，Codex 路径使用配置里的 `codex`。

1. 用 `publisher.begin(slots)` 建立预检查批次，执行 `run_batch(publisher, batch, codex)`。读取 `publisher.state()["batch"]`，展示当轮核对清单，等待用户确认其批次 ID。
2. 收到确认后，用 `publisher.confirm(batch_id)` 继续同一批次，再交给 `run_batch`。最终点击由 `DouyinPublish.submit` 执行并写入台账。确认与发布结果以同一工作台台账为准。

01 号和 02 号的界面布局可能不同。分别观察账号、选片页、AI 声明和最终按钮的位置。每步用当前画面定位，互相独立地核验和汇报。

[效卫文字输入](https://www.xiaowei.xin/ios-sign/support/828) · [效卫设备列表](https://www.xiaowei.xin/ios-sign/support/837) · [启动应用](https://www.xiaowei.xin/ios-sign/support/831) · [设备截图](https://www.xiaowei.xin/ios-sign/support/834) · [屏幕控制](https://www.xiaowei.xin/ios-sign/support/819)
