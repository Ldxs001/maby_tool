# MDEditor 方言 LoRA · v20（实验性）

> **实验性发布。** 这是个人项目的中间产物，不是成品级能力，也不承诺生产可用。
> 判据、短板与失败模式都写在下面；请按「能出可用草稿、偶尔要校对」来预期它。
> 若要用于正式流程，务必自带题册复测后再决定。

Qwen3-4B 的 LoRA adapter，让基座学会写 **MDEditor 方言**：自然语言进，方言标记出。

```
输入  在人后写上标你好
输出  人^{你好}
```

- 基座：`Qwen/Qwen3-4B`（Apache-2.0）
- 形态一：LoRA adapter，r=16 / α=32，作用于 `q,k,v,o,gate,up,down` 七个投影，**33.0M 个可训练参数**（126 MB，fp32）
- 形态二：合并后量化的 **Q4_K_M GGUF**（2.33 GiB），给 LM Studio / Ollama / llama.cpp 直接用
- 判定：分布外判定册 **44/54 = 81.5% PASS**，同一册子跑裸基座 **3/54 = 5.6%**

## 获取

权重不在本仓库。二进制进 git 有三个坏处：git 对二进制不做增量压缩，每版多一份全量；不可撤销地留在历史里；各托管平台单文件上限还不一样。

所以按通行做法分工：**权重住模型站，仓库只放文档、报告与样例。**

| 用途 | 位置 |
|---|---|
| adapter + 分词器 + Q4_K_M GGUF + 模型卡 | 魔搭 `sm001108/MDE-Qwen3-4B-lora-v20-experimental` |
| 评估报告、样例、本文档 | 本目录 |

```python
# 魔搭（国内直连）
from modelscope import snapshot_download
d = snapshot_download("sm001108/MDE-Qwen3-4B-lora-v20-experimental")
```

```bash
# 只要 GGUF 一个文件
modelscope download --model sm001108/MDE-Qwen3-4B-lora-v20-experimental \
  --include 'MDE-Qwen3-4B-lora-v20-experimental-Q4_K_M.gguf' ./
```

Hugging Face 暂不同步：这是一套中文语料上训的方言模型，HF 在国内既难拉也难推，先只维护魔搭一处，避免两边版本漂移。

校验值（与本目录 `adapter/CHECKSUMS.txt`、模型站 `CHECKSUMS.txt` 三处一致）：

```
b27d034118bf20ae46882031262dd961aa35e0a0304ec7300dc3f7af1a16a434  adapter_model.safetensors  132187888 字节
```

GGUF 的 sha256 见模型站 `CHECKSUMS.txt`。

## 怎么用（adapter）

```python
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer
from peft import PeftModel

tok = AutoTokenizer.from_pretrained(d)                       # 分词器随权重包提供
base = AutoModelForCausalLM.from_pretrained("Qwen/Qwen3-4B",
                                            torch_dtype=torch.bfloat16, device_map="auto")
model = PeftModel.from_pretrained(base, d).eval()

msgs = [{"role": "user", "content": "在人后写上标你好"}]
ids = tok.apply_chat_template(msgs, add_generation_prompt=True, return_tensors="pt",
                              return_dict=False, enable_thinking=False).to(model.device)
out = model.generate(ids, max_new_tokens=128, do_sample=False,
                     eos_token_id=tok.convert_tokens_to_ids("<|im_end|>"))
print(tok.decode(out[0][ids.shape[-1]:], skip_special_tokens=True))
# 人^{你好}
```

三点必须注意：

- **`enable_thinking=False` 别漏**。漏了会多一段空思考块：`enable_thinking=True` 输出 `<think>\n\n</think>\n\n人^{你好}`，内容对、但前缀是垃圾。关不掉就按 `</think>` 截断取后半段（评估时就是这么做的）。
- **模板没改过**。`chat_template.jinja` 与 Qwen3-4B 官方模板逐字相同（4168 字符），已内嵌进 `tokenizer_config.json`，`AutoTokenizer.from_pretrained(模型目录)` 开箱可用。
- 建议 `do_sample=False`，采样会让成对标记更容易断。

发布前用发布目录实挂过（原生 PEFT，无补丁）：`lora_B` 非零 **252/252**；同一提示词裸基座输出「这句话有点不太清楚…」，挂 adapter 输出 `人^{你好}`；与评估缓存同题逐字相同。挂上去就生效，没有「读到了但没起作用」的静默失败。

## 怎么用（GGUF）

文件：`MDE-Qwen3-4B-lora-v20-experimental-Q4_K_M.gguf`（2.33 GiB，含分词器与对话模板）。

- **LM Studio**：模型目录里放这个文件，加载即用。
- **llama.cpp**：`llama-cli -m <gguf> --jinja -p "在人后写上标你好"`。带 `--jinja` 才会走内嵌模板。
- **Ollama**：写 Modelfile `FROM ./MDE-Qwen3-4B-lora-v20-experimental-Q4_K_M.gguf`。

同样要关思考。llama.cpp 服务端可在请求里带 `"chat_template_kwargs": {"enable_thinking": false}`；不方便传时，取 `</think>` 之后的内容即可。

这份 GGUF 发布前实测过：`arch=qwen3`、36 层、词表 151936、`file_type=Q4_K_M`；同一提示词输出 `人^{你好}`，与评估缓存 `OOD03` 逐字相同。

## 成绩

| 卷 | 结果 | 说明 |
|---|---|---|
| OOD 判定册 | **44/54 = 81.5%** | 唯一判定依据，四条门槛全过 → PASS |
| 裸基座 · 同册 | 3/54 = 5.6% | 对照，Δ **+75.9 个百分点** |
| 同源卷 | 279/296 = 94.3% | 分布内，只报数、不进判定 |

OOD 分场景：真实写作场景 10/10、低配运行器 4/4、用户原话 11/13、手工题 16/23、边界题 3/4。
分题型：生成类 29/35、问答类 7/10、缺参类 8/9。

判定门槛在评估前固定：总体 ≥60%、用户原话组 ≥60%、缺参产物 ≥50%、语法清单题必过。
`reports/` 里同时给了两份 **FAIL** 报告（v17_ood 57.5%、v18 70.0%）——同一套门槛，v18 总额已过线却仍因「用户原话组」与「语法清单题」两条未过而判 FAIL。门槛没有为最终这一版调过。

## 已知短板

失败集中在三类，都是「槽位值域没教够」，不是理解错误：

| 类型 | 表现 | 诊断码 |
|---|---|---|
| 参数个数不匹配 | 两栏写了一个比例段：`@@ begin fill{60%}` | `D202` |
| 取值枚举越界 | 页码写了 `{2}`，合法值是 `noll/1/i/I` | `D232` |
| 成对标记缺一半 | 有 `@@ begin color` 没有 `@@ end color` | `D212` |

另外：长脚本（一次生成整段可执行 run）的教学样本偏少，短标记类明显更稳。
**因此不要把它当「替代人写语法」的成品**。它是「能给出可用草稿、偶尔需要校对」的助手：81.5% 这个数字的 95% 置信区间是 69.2%–89.6%，下限并不宽裕。

## 目录

```
adapter/     配置、对话模板、校验值与下载指引（权重本身在模型站）
reports/     4 份评估报告（脱敏）——只有判定与汇总，不含题目与模型输出
samples/     120 条样例：训练 100 / 同源 20 / OOD 8
```

`samples/` 用于展示数据的形态与标注方式，**不足以训练出同等模型**：它按能力点做了保底抽样，题面与参数分布都不是全量。本包也不包含数据生成器、评估器与训练脚本。

## 许可

本目录**不适用**所在仓库根部的 AGPL-3.0，采用分文件许可：

| 范围 | 许可 |
|---|---|
| adapter 权重与配置、Q4_K_M GGUF | Apache License 2.0 |
| `reports/` `samples/` 与本文档 | CC BY-SA 4.0 |

基座声明见 [`NOTICE.md`](NOTICE.md)。署名：wUwproject。
