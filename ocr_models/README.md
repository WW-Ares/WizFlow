# WizFlow OCR 模型目录

本目录由用户直接管理，绿色包不会把它放在 `_internal` 中。

内置模型：

- `PP-OCRv6_det_small.onnx`：PP-OCRv6 Small 文字检测
- `PP-OCRv6_rec_small.onnx`：PP-OCRv6 Small 文字识别

可选高精度模型：

- `PP-OCRv6_rec_medium.onnx`：PP-OCRv6 Medium 文字识别

Medium 默认不随程序提供。可以在 设置 → 文字识别 → 模型 中选择 `Medium（可选）`，
然后点击旁边的“下载地址”按钮，在浏览器中打开并下载。

官方模型集合：
<https://www.modelscope.cn/collections/PaddlePaddle/PP-OCRv6?utm_source=chatgpt.com>

Medium 识别模型直接下载：
<https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6/rec/PP-OCRv6_rec_medium.onnx?utm_source=chatgpt.com>

文件名必须为 `PP-OCRv6_rec_medium.onnx`。
文件大小：76,629,984 bytes
SHA256：`EEF444829DBBE18D7FEA59A3F6EB75647518D2B3A9568D27C92E42940204894B`

替换模型文件后，可在设置页点击“识别检测”验证加载和识别结果。
自定义模型会标记为未校验；文件缺失、损坏或格式不兼容时，程序会报错并回退 CPU。
