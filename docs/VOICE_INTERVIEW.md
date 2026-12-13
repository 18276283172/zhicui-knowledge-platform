# 语音模拟面试

## 操作流程

进入“AI面试陪练”，将“作答方式”改为“语音模拟面试”，选择岗位、资料与题数后开始。

每道题可自动朗读，也可手动播放。默认使用本地中文朗读模型，可调整速度，或选择系统提供的其他声音。自动播放被浏览器阻止时可点击题目播放器播放。点击“开始录音回答”，允许麦克风权限；音量条与时长表示录音状态。点击“停止并转写”，检查或修改转写预览，再点“使用转写文本填入回答”，最后由本人点击“提交回答并点评”。不会自动提交或自动调用点评模型。

回答后沿用现有知识库出题、追问、原文引用与评分复盘。历史记录及Markdown导出含已确认的文字回答、语音轮次与录音时长；原始音频不存入历史。评分依据是确认后的文字，不是声纹、情绪或口音评分。时长来自录音或客户端提交，仅作个人练习参考。

## 录音与隐私

- 录音最长180秒，浏览器转成16kHz单声道16位PCM WAV；也可上传相同格式的WAV。服务拒绝不足1秒、超长、截断、非WAV、错误格式及几乎静音的音频。
- 音频在当前知萃服务中本地识别，不发给第三方语音API，也不写入磁盘。浏览器暂存录音以便回放；关闭练习、切换轮次或刷新后清除。
- 临时转写按账号与工作区隔离，仅本人可读，前端取到结果后清除。未清除结果10分钟到期；每用户/工作区最多8个近期任务，全服务最多64个，ASR一次只处理1段录音，模型在网关进程中共享。
- 回答文字经本人确认提交后，会发送给现有点评模型。题目默认由本服务内的中文模型朗读，也可切换系统/浏览器声音；若选择浏览器提供的在线声音，则遵循该浏览器的语音服务设置。本地题目语音只在内存缓存，按账号与工作区隔离，最多8条且总计不超过32MB，10分钟到期，不写入磁盘。
- 离开面试页、页面隐藏或关闭页面会停止麦克风、朗读及播放，取消当前未完成的语音操作；已经填入回答的文字保留在当前页面。麦克风拒绝、缺失或被占用时显示具体提示，可以使用文字回答。
- 远程网站使用麦克风需要HTTPS，本机可使用localhost。团队只读成员不能开始语音任务；所有POST沿用登录、工作区权限与CSRF检查。

## 安装与部署

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe deploy\setup_voice.py
.\.venv\Scripts\python.exe deploy\setup_voice_tts.py
```

Ubuntu在项目虚拟环境执行相同命令（将Python路径改为`.venv/bin/python`），在服务用户可读的位置准备模型，然后重启应用。识别模型默认目录为`models/voice/sensevoice-int8-20250909`，可使用`ZC_SPEECH_MODEL_DIR`指定；中文朗读默认目录为`models/voice/chinese-tts`，可用`ZC_TTS_MODEL_DIR`指定。`ZC_SPEECH_ENABLED=0`关闭识别。未安装模型时，文字面试仍然可用。

依赖固定为`sherpa-onnx==1.13.8`，SenseVoice int8 2025-09-09模型归档约166MB，中文朗读使用VITS AISHELL3，归档约32MB。下载器固定官方URL和SHA256，仅提取指定模型文件，不执行任意归档路径。模型不打入源码包，也不会在用户第一次录音时自动下载。

官方说明：[SenseVoice预训练模型](https://k2-fsa.github.io/sherpa/onnx/sense-voice/pretrained.html)、[Python接口](https://github.com/k2-fsa/sherpa-onnx/blob/master/python-api-examples/offline-sense-voice-ctc-decode-files.py)、[中文朗读模型](https://k2-fsa.github.io/sherpa/onnx/tts/pretrained_models/vits.html)。

## 接口与验证

GET `/api/interview/speech/options`、`/api/interview/speech/jobs?id=…`；POST `start`（面试id、当前version、audio为base64 WAV）、`discard`（语音任务id）。开始转写前通过私有工作区服务检查该面试属于当前用户、题目未提交且版本一致。后续提交回答仍由原有版本锁防止重复点评。

POST `read`（面试id、当前version）返回该用户当前面试题的WAV语音，不接受客户端任意文字。沿用账号、工作区、CSRF及版本校验。

`/api/interview/answer`可附`delivery: {mode:"voice", seconds:30, edited:false}`，限制1–180秒，过滤额外字段。ASR不会调用点评模型、改动面试轮次或自动产生评分。

测试覆盖输入格式/时长/静音、失败资源释放、全局并发与节流、任务到期/清除、身份伪造/跨账号/跨工作区/只读权限、已确认语音回答的历史与导出。使用官方公开音频验证实际模型，用隔离测试账号和浏览器模拟麦克风验证网页流程；不读取用户麦克风进行测试。
