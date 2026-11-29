# adapter · 权重不在仓库里（实验性发布）

二进制权重放在模型站，本目录只保留**挂载必需的配置、模板与校验值**。

| 文件 | 说明 |
|---|---|
| `adapter_config.json` | r=16 / α=32，目标模块 `q,k,v,o,gate,up,down`；基座名已写成公开的 `Qwen/Qwen3-4B` |
| `chat_template.jinja` | Qwen3-4B 官方模板（与基座逐字相同，未改动） |
| `CHECKSUMS.txt` | 权重与分词器的 sha256、字节数 |
| `权重` | **不在本目录**，从模型站下载（见下） |

`tokenizer_config.json` 在模型站那份里内嵌了对话模板（+4KB），否则 `apply_chat_template` 会报「没有模板」。训练产物本身把模板单独存成 `.jinja`，这里补进配置只为开箱可用，模板内容没变。

## 下载

```python
from modelscope import snapshot_download
adapter_dir = snapshot_download("sm001108/MDE-Qwen3-4B-lora-v20-experimental")
```

```bash
# 只想拿配置和模板，不下 126MB 权重时，可直接用本目录的两个文件
modelscope download --model sm001108/MDE-Qwen3-4B-lora-v20-experimental \
  --include 'adapter_config.json' './adapter'
```

同一个模型仓里还带一份合并后量化的 `Q4_K_M` GGUF（2.33 GiB），不想装 PEFT 就直接用它，加载方式见根目录 README。

## 校验

```bash
sha256sum adapter_model.safetensors
# 应为 b27d034118bf20ae46882031262dd961aa35e0a0304ec7300dc3f7af1a16a434
```

与训练产物逐字节一致（fp32 原样，未做精度转换）。

## 为什么 bf16 版本没有了

早先为塞进 git 把权重转过 bf16（63MB），那是绕 100MB 单文件上限的权宜之计。模型站走 LFS，
单文件上限是 50GB 量级，限制不存在了——**能忠实就不做有损转换**，所以只发 fp32。

## 这是实验性产物

adapter 与同仓 GGUF 均为个人实验的中间版本，判定册成绩 81.5%（44/54），按「可用草稿」定位，
不作生产级质量承诺。要用于正式流程，请用你自己的题册复测。
