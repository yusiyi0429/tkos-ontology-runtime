# world-json-v1：规范字节与 SHA-256

本文把 `src/memory_service_runtime/governed/canon.py` 的现有行为写成可由其他语言实现的规则（#243）。配套的 [69 条固定向量](world-json-v1-vectors.json) 给出输入、规范字节和摘要，或拒绝原因。本文与向量一起属于 `world-json-v1` 的契约材料；后续改规则或向量须走 ADR。此次只记现状，不改已锁版的 world 0.2、0.3 契约、登记、profile 或迁移。

world 0.4 契约稿尚待 #241 定稿；起草时直接引用本规范与向量。

## 1. 输入与解析

- 字节输入必须是 UTF-8，按严格解码处理；UTF-8 BOM 不剥除，带 BOM 的 JSON 文本拒绝。
- 文本按 JSON 语法解析，允许首尾 JSON 空白。对象、数组与标量都可以是顶层值；尾逗号、前导零、空输入、未转义控制字符拒绝。
- 对象的键是字符串，解码后同一对象内的键不得重复：`"a"` 与 `"\u0061"` 是同一个键；嵌套对象逐个检查。
- 字符串与键必须能编码成 UTF-8。正确的 JSON surrogate 对解码为一个非 BMP 字符；孤立的高、低 surrogate 拒绝。Unicode 文本保持原值，不做 NFC/NFD 等归一化。
- `NaN`、`Infinity`、`-Infinity` 与浮点溢出（例如 `1e999`）拒绝。有限的下溢按 binary64 舍入，`1e-999` 成为 `0.0`。
- 没有小数点或指数的数字按十进制整数解析，保留其精确值；有小数点或指数的按 IEEE 754 binary64、最近值舍入且中点取偶数解析。两种数值类别须保留，不能把 `1.0` 变成整数 `1`。

本实现的拒绝通常是 `CanonError`（`ValueError` 的子类）。整数位数的例外见第 4 节。JSON 文本不能表达非字符串键、tuple 或其他宿主语言对象；Python 值入口的检查另见第 6 节。

对应向量：`reject-non-utf8`、`reject-utf8-surrogate`、`reject-utf8-bom`、`reject-*duplicate-key`、`reject-surrogate-*`、`string-surrogate-pair`、`string-combining`、`string-precomposed`、`reject-nan`、`reject-*infinity`、`reject-float-overflow`、`float-underflow`、`reject-trailing-comma`、`reject-leading-zero`、`reject-empty`、`reject-unescaped-control`。

## 2. 容器与字面值

- 输出编码为 UTF-8，不加 BOM、缩进、空格或末尾换行。对象项之间只用 `,`，键和值之间只用 `:`；数组项之间只用 `,`。
- 对象键递归按 Unicode 码点序比较，从第一个不同的码点决定顺序；共同前缀相同时短键在前。
- 数组保持原顺序；空对象、空数组为 `{}`、`[]`；布尔值为 `true`、`false`，空值为 `null`。

例：`{"𝄞":6,"Ａ":5,"":4,"中":3,"a":2,"B":1}` 输出为 `{"B":1,"a":2,"中":3,"":4,"Ａ":5,"𝄞":6}`。其中 U+E000 < U+FF21 < U+1D11E。该键序与 RFC 8785 的 UTF-16 码元序不同；本方案没有声称符合 RFC 8785。

对应向量：`key-codepoint-order`、`key-prefix-order`、`recursive-key-order`、`array-order`、`empty-object`、`empty-array`、`true`、`false`、`null`。

## 3. 字符串转义

字符串用双引号包围，逐字符处理：

| 字符 | 输出的 JSON 文本 |
|---|---|
| 双引号、反斜杠 | `\"`、`\\` |
| U+0008、000C、000A、000D、0009 | `\b`、`\f`、`\n`、`\r`、`\t` |
| 其余 U+0000–U+001F | `\u00xx`，十六进制小写、四位补零，例如 `\u001b` |
| 其余可编码的字符 | 原字符的 UTF-8 字节 |

`/`、U+007F、U+2028、U+2029、中文、emoji 都原样输出。输入转义的选择不保留，例如 `"\u4e2d"` 输出 `"中"`。

对应向量：`string-newline`、`string-tab`、`string-backspace`、`string-formfeed`、`string-carriage-return`、`string-nul`、`string-escape`、`string-quote`、`string-backslash`、`string-slash`、`string-delete`、`string-line-separator`、`string-paragraph-separator`、`string-chinese`、`string-emoji`。

## 4. 数字

### 整数

输出十进制整数，无前导 `+` 或多余的 `0`；负整数保留 `-`，整数 `-0` 输出 `0`。超过 64 位仍保留精确值，例如 `18446744073709551617` 原样输出。

当前进程使用 Python 默认的十进制整数转换上限 **4300 位**（符号不计入位数）。4300 位可以解析和输出；4301 位在解析或整数转文本时抛普通 `ValueError`，没有被包装为 `CanonError`。这是现有运行环境的限制，`canon.py` 没有自行设置它；修改 `PYTHONINTMAXSTRDIGITS` 或调用 `sys.set_int_max_str_digits` 会改变边界。配套测试临时固定为 4300 并恢复原值，以便验证此默认口径。本文不改变限制或异常类型，也不据此承诺 HTTP 层的错误码。

对应向量：`integer-zero`、`integer-negative-zero`、`integer-negative`、`integer-int64-boundary`、`integer-uint64-plus-one`、`integer-100-digits`、`integer-4300-digits`、`reject-integer-4301-digits`。

### 浮点数

输出 binary64 的最短往返十进制表示，与当前 Python `float.__repr__` 一致：取能重新解析为同一 binary64 值的最短有效十进制数字；等长时取最接近精确值者，中点取偶数。设这一表示首位非零数字的十进制指数为 `e`，当 `-4 <= e < 16` 时用定点，其余用科学记数。

- 定点没有小数部分时仍写 `.0`；`100.0` 保留 `.0`。
- 科学记数用小写 `e`；指数符号必须给出，绝对值至少两位（不足补零）；尾数只有一位时不加 `.0`。
- 浮点正零是 `0.0`，负零是 `-0.0`。
- 先按 binary64 解析，再输出；例如 `9007199254740993.0` 输出 `9007199254740992.0`。

| 输入 | 规范文本 |
|---|---|
| `0.10000000000000001` | `0.1` |
| `1e15` | `1000000000000000.0` |
| `1e16` | `1e+16` |
| `1e-4` | `0.0001` |
| `1e-5` | `1e-05` |
| `1e-7` | `1e-07` |
| `2.5e21` | `2.5e+21` |
| `1.7976931348623157e308` | `1.7976931348623157e+308` |
| `5e-324` | `5e-324` |

对应向量：所有 `float-*` 条目，包括 `float-one`、`float-negative-zero`、`float-exponent-zero` 与上述边界。

解析使用的 `int`/`float` 入口与整数转换限制可对照 [Python 3.12 JSON 文档](https://docs.python.org/3.12/library/json.html#json.load)及 [sys 的整数位数配置](https://docs.python.org/3.12/library/sys.html#sys.set_int_max_str_digits)；最近值、中点取偶数及最短往返的实现依据见 [CPython 3.12 的 dtoa 源码](https://github.com/python/cpython/blob/3.12/Python/dtoa.c)。上述向量分别在 Python 3.12、3.13 上复核。

## 5. 摘要与向量格式

摘要为规范 UTF-8 字节的 SHA-256，输出 64 个小写十六进制字符。空对象的规范字节是 `7b7d`，摘要是 `44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a`（向量 `empty-object`）。

`canonicalize` 和 `digest` 保留所有字段，包括名为 `canonical_hash`、`manifest_hash` 的字段（`hash-field-preserved`）。需要避免摘要自包含的调用方在算摘要前排除相应字段；`digest_excluding` 只去掉明确指定的顶层键，嵌套同名键保留（`tests/protocol_a1/test_canon.py::test_digest_excluding_removes_only_top_level_keys`）。UUID、日期等模型值的转换由各调用方先完成，不属于本规范。

向量文件顶层为 `scheme` 与 `vectors`。每条有唯一 `name`，输入是 `input`（JSON 文本）或 `input_hex`（原始字节十六进制），二者取一：

- 接受：`canonical` 是规范 JSON 文本，`sha256` 是它的 UTF-8 字节摘要。读取向量外层 JSON 后再编码 `canonical`，不把外层的转义字符当成结果字节。
- 拒绝：`reject` 给原因，不给规范文本或摘要。`integer-digit-limit` 对应普通 `ValueError`，其余对应 `CanonError`。

期望文本是固定字面值，摘要从这些期望字节独立计算；测试运行时不从被测实现生成期望值。执行：`uv run pytest tests/protocol_a1/test_canon.py tests/test_governed_hashing.py -q`。

## 6. Python 值入口与范围

`canonicalize` 也接受 Python 的 `dict`、`list`、`tuple`、`str`、`int`、有限 `float`、`bool`、`None`；tuple 按 JSON 数组输出。非字符串键、不可编码字符串、非有限浮点与其他类型拒绝为 `CanonError`。非字符串键由 `tests/protocol_a1/test_canon.py::test_non_string_key_rejected` 覆盖，不放进 JSON 文本向量。

本文记录当前行为；HTTP 请求体大小、模型字段限制、递归深度与资源耗尽属于各入口边界，本向量集不为它们定义新的额度或状态码。原有 `tests/test_governed_hashing.py` 继续钉住存量修订、请求与 workspace 的摘要，保持原样。
