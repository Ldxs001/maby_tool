# NOTICE

本目录中的 LoRA adapter、以及模型站同仓的 Q4_K_M GGUF（合并量化版），均为下列基座模型的衍生权重：

    Qwen3-4B
    Copyright (c) Alibaba Cloud
    Licensed under the Apache License, Version 2.0
    https://modelscope.cn/models/Qwen/Qwen3-4B

## 性质

本发布为**实验性**产物：个人项目在单一任务（MDEditor 方言）上的微调结果，判定册 44/54 = 81.5%。
不构成生产级质量承诺，也不代表基座模型的原厂能力表述。使用者应自行用自有题册验证。

## 使用与再分发

1. 使用本 adapter 必须同时遵守 Qwen3-4B 的 Apache-2.0 条款。
2. 再分发本 adapter 或其衍生权重时，须保留本 NOTICE 与本目录 LICENSE。
3. 本 adapter 不改变基座的能力边界与责任归属，输出内容由使用者自行校验。

## 训练与评估

adapter 由 wUwproject 训练与评估。训练数据、评估题册、生成与评估工具不在本目录内发布。

## 第三方组件

训练与评估过程中使用了若干开源工具链，均不构成对本 adapter 的额外许可限制。
adapter 文件本身只包含低秩增量参数，不含基座权重。
