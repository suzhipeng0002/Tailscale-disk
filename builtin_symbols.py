"""Built-in commands, functions, types, and keywords definitions for 13 languages."""

from __future__ import annotations

import builtins as py_builtins
import datetime as py_datetime
import importlib
import inspect
import io as py_io
import keyword as py_keyword
import re
import subprocess as py_subprocess
import sys
from pathlib import Path
from typing import Any

# Maps language -> (stub_filename, stub_ext, comment_prefix)
_LANG_STUB_META: dict[str, tuple[str, str, str]] = {
    "python": ("builtins.pyi", "py", "#"),
    "js": ("lib.es.d.ts", "ts", "//"),
    "c": ("stdlib.h", "h", "//"),
    "java": ("java.base.java", "java", "//"),
    "csharp": ("System.cs", "cs", "//"),
    "kotlin": ("kotlin-stdlib.kt", "kt", "//"),
    "go": ("builtin.go", "go", "//"),
    "rust": ("core_prelude.rs", "rs", "//"),
    "swift": ("Swift.swift", "swift", "//"),
    "ruby": ("core.rb", "rb", "#"),
    "php": ("standard.php", "php", "//"),
    "shell": ("shell-builtins.sh", "sh", "#"),
    "sql": ("sql-standard.sql", "sql", "--"),
}

# Tuple format: (category, signature, summary, example)
_Entry = tuple[str, str, str, str]

_PYTHON_EXTRA: dict[str, _Entry] = {
    "def": ("关键字", "def name(params) -> ReturnType:", "定义函数或方法。", "def add(a: int, b: int) -> int:\n    return a + b"),
    "class": ("关键字", "class Name(Base):", "定义类类型。", "class User:\n    def __init__(self, name: str): self.name = name"),
    "async": ("关键字", "async def / async for / async with", "声明异步协程函数、异步迭代器或异步上下文管理器。", "async def fetch():\n    return await client.get(url)"),
    "await": ("关键字", "result = await awaitable", "挂起当前协程，等待可等待对象（Coroutine/Task/Future）完成。", "data = await asyncio.sleep(1)"),
    "yield": ("关键字", "yield value / yield from iterable", "在生成器函数中产出值并暂停执行，保留局部状态。", "def gen():\n    yield 1\n    yield 2"),
    "return": ("关键字", "return [expression]", "结束当前函数执行并将结果返回给调用方，省略时返回 None。", "return total"),
    "import": ("关键字", "import module [as alias]", "导入模块并将其绑定到当前命名空间。", "import json as js"),
    "from": ("关键字", "from module import name [as alias]", "从指定模块导入特定对象，或配合 yield/raise 使用。", "from pathlib import Path"),
    "with": ("关键字", "with expr [as target]:", "进入上下文管理器，退出代码块时自动执行资源清理（__exit__）。", "with open('a.txt') as f:\n    text = f.read()"),
    "try": ("关键字", "try: ... except Exc as e: ... finally: ...", "捕获并处理代码块中抛出的异常。", "try:\n    risky()\nexcept ValueError as e:\n    print(e)"),
    "except": ("关键字", "except [ExceptionType [as e]]:", "匹配并处理 try 代码块中抛出的指定异常。", "except OSError as err:\n    log(err)"),
    "finally": ("关键字", "finally:", "无论是否发生异常，都会在退出 try 语句前执行的清理块。", "finally:\n    conn.close()"),
    "raise": ("关键字", "raise [Exception [from cause]]", "主动抛出异常，或在 except 块中重新抛出当前异常。", "raise ValueError('invalid input')"),
    "lambda": ("关键字", "lambda args: expression", "创建匿名单表达式函数。", "key = lambda x: x.lower()"),
    "match": ("关键字", "match subject: case pattern:", "结构化模式匹配（Python 3.10+）。", "match status:\n    case 200: ok()"),
    "case": ("关键字", "case pattern [if guard]:", "match 语句中的匹配分支。", "case [x, y]: print(x, y)"),
    "for": ("关键字", "for target in iterable:", "遍历可迭代对象中的每个元素。", "for i, v in enumerate(items):\n    print(i, v)"),
    "while": ("关键字", "while condition:", "当条件为真时重复执行循环体。", "while n > 0:\n    n -= 1"),
    "if": ("关键字", "if condition: ... elif ... else:", "根据布尔条件执行分支代码。", "if x > 0:\n    print(x)"),
    "elif": ("关键字", "elif condition:", "if 语句的附加条件分支。", "elif x == 0:\n    print('zero')"),
    "else": ("关键字", "else:", "if/for/while/try 的兜底分支。", "else:\n    fallback()"),
    "pass": ("关键字", "pass", "空操作占位符，语法需要语句但无需执行任何动作时使用。", "class Empty:\n    pass"),
    "break": ("关键字", "break", "立即跳出最近一层 for/while 循环。", "if done:\n    break"),
    "continue": ("关键字", "continue", "跳过当前循环剩余语句，进入下一轮迭代。", "if skip:\n    continue"),
    "assert": ("关键字", "assert condition[, message]", "调试断言，条件为假时抛出 AssertionError。", "assert len(items) > 0, 'empty'"),
    "del": ("关键字", "del target", "删除变量绑定、列表元素或字典键。", "del cache[key]"),
    "global": ("关键字", "global name1, name2", "声明函数内对模块级全局变量的写入引用。", "global COUNTER\nCOUNTER += 1"),
    "nonlocal": ("关键字", "nonlocal name", "声明嵌套函数对外层非全局作用域变量的写入引用。", "nonlocal count\ncount += 1"),
    "in": ("关键字", "x in container / for x in iterable", "成员资格判断运算符，或在 for 循环中指定迭代对象。", "if 'a' in data: ..."),
    "is": ("关键字", "a is b / a is not None", "对象身份比较运算符（比较内存地址是否同一对象）。", "if val is None: ..."),
    "not": ("关键字", "not expr", "逻辑非运算符。", "if not ready: return"),
    "and": ("关键字", "a and b", "短路逻辑与运算符。", "if ok and count > 0: ..."),
    "or": ("关键字", "a or b", "短路逻辑或运算符。", "name = raw or 'default'"),
    "True": ("内置常量", "True: bool", "布尔真值单例。", "enabled = True"),
    "False": ("内置常量", "False: bool", "布尔假值单例。", "enabled = False"),
    "None": ("内置常量", "None: NoneType", "表示空值/无返回值的单例对象。", "result = None"),
    "os": ("标准库模块", "import os", "操作系统接口模块，提供路径、环境变量、进程与文件系统操作。", "os.environ.get('PATH')"),
    "sys": ("标准库模块", "import sys", "Python 解释器运行时参数与系统接口（argv、stdin/stdout、path、exit）。", "sys.exit(0)"),
    "json": ("标准库模块", "import json", "JSON 编码与解码模块（loads/dumps/load/dump）。", "json.loads('{\"ok\": true}')"),
    "re": ("标准库模块", "import re", "正则表达式匹配与替换模块（search/match/findall/sub/compile）。", "re.search(r'\\d+', text)"),
    "Path": ("标准库类", "class pathlib.Path(*pathsegments)", "面向对象的文件系统路径类（exists/read_text/write_text/iterdir/resolve）。", "Path('config.json').read_text()"),
    "subprocess": ("标准库模块", "import subprocess", "创建并管理子进程，连接输入输出管道（run/Popen）。", "subprocess.run(['ls', '-la'], check=True)"),
    "asyncio": ("标准库模块", "import asyncio", "Python 异步 I/O 框架（run/gather/create_task/sleep）。", "asyncio.run(main())"),
    "threading": ("标准库模块", "import threading", "多线程并发模块（Thread/Lock/Event/RLock）。", "threading.Thread(target=worker, daemon=True).start()"),
}

_LANG_BUILTINS: dict[str, dict[str, _Entry]] = {
    "js": {
        "console": ("内置对象", "declare var console: Console", "控制台日志与调试输出接口（log/warn/error/table/time）。", "console.log('ready', data);"),
        "fetch": ("Web API", "function fetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response>", "发起异步 HTTP 网络请求并返回 Response Promise。", "const res = await fetch('/api/overview');\nconst data = await res.json();"),
        "Promise": ("内置类", "class Promise<T> { constructor(executor); then(); catch(); finally(); static all(); static race(); }", "表示异步操作的最终完成或失败及其结果值。", "await Promise.all([taskA(), taskB()]);"),
        "Array": ("内置类", "class Array<T> { map(); filter(); reduce(); find(); includes(); slice(); push(); }", "有序集合类型，提供丰富的函数式迭代与变更方法。", "const ids = items.filter(x => x.ok).map(x => x.id);"),
        "Object": ("内置类", "class Object { static keys(); static values(); static entries(); static assign(); static fromEntries(); }", "所有 JavaScript 对象的基类与对象操作工具集。", "Object.entries(obj).forEach(([k, v]) => console.log(k, v));"),
        "JSON": ("内置对象", "namespace JSON { function parse(text: string): any; function stringify(value: any): string; }", "JSON 文本解析与序列化内置命名空间。", "const text = JSON.stringify(payload, null, 2);"),
        "Math": ("内置对象", "namespace Math { max(); min(); floor(); ceil(); round(); random(); abs(); hypot(); }", "数学常量与数值计算函数集合。", "const pct = Math.round((used / total) * 100);"),
        "Date": ("内置类", "class Date { constructor(value?); getTime(); toISOString(); toLocaleString(); static now(); }", "日期与时间表示及格式化类。", "new Date().toISOString();"),
        "Map": ("内置类", "class Map<K, V> { get(); set(); has(); delete(); clear(); size; }", "保持插入顺序的键值对集合，支持任意类型作键。", "const cache = new Map();\ncache.set('k', 1);"),
        "Set": ("内置类", "class Set<T> { add(); has(); delete(); clear(); size; }", "存储唯一值的集合类型。", "const seen = new Set([1, 2, 3]);"),
        "RegExp": ("内置类", "class RegExp { test(str: string): boolean; exec(str: string); }", "正则表达式对象，用于模式匹配与文本提取。", "new RegExp('^test', 'i').test(name);"),
        "Error": ("内置类", "class Error { constructor(message?: string); name: string; message: string; stack?: string; }", "运行时错误对象基类。", "throw new Error('HTTP 500');"),
        "URL": ("Web API", "class URL { constructor(url: string, base?: string); pathname; searchParams; hostname; }", "标准 URL 解析与构造器。", "new URL('/api/files', location.origin);"),
        "setTimeout": ("全局函数", "function setTimeout(handler: Function, timeout?: number, ...args): number", "延迟指定毫秒后执行一次回调函数，返回定时器 ID。", "const id = setTimeout(() => close(), 2000);"),
        "setInterval": ("全局函数", "function setInterval(handler: Function, timeout?: number, ...args): number", "按固定毫秒间隔周期性执行回调函数。", "const timer = setInterval(tick, 1000);"),
        "clearTimeout": ("全局函数", "function clearTimeout(id?: number): void", "取消由 setTimeout 创建的延时任务。", "clearTimeout(toastTimer);"),
        "clearInterval": ("全局函数", "function clearInterval(id?: number): void", "停止由 setInterval 创建的周期定时器。", "clearInterval(timer);"),
        "requestAnimationFrame": ("Web API", "function requestAnimationFrame(callback: FrameRequestCallback): number", "在下一次浏览器重绘前调度动画回调。", "requestAnimationFrame(renderFrame);"),
        "encodeURIComponent": ("全局函数", "function encodeURIComponent(uriComponent: string): string", "对 URI 查询参数片段进行百分号编码。", "const q = encodeURIComponent(path);"),
        "decodeURIComponent": ("全局函数", "function decodeURIComponent(encodedURI: string): string", "解码由 encodeURIComponent 编码的字符串。", "decodeURIComponent(raw);"),
        "parseInt": ("全局函数", "function parseInt(string: string, radix?: number): number", "将字符串按指定进制解析为整数。", "parseInt('42', 10);"),
        "parseFloat": ("全局函数", "function parseFloat(string: string): number", "将字符串解析为浮点数。", "parseFloat('3.14');"),
        "document": ("DOM 全局", "declare var document: Document", "当前页面的 DOM 文档根节点（getElementById/querySelector/createElement）。", "document.getElementById('app');"),
        "window": ("浏览器全局", "declare var window: Window", "浏览器全局窗口对象，包含定时器、事件、存储与位置 API。", "window.addEventListener('resize', onResize);"),
        "localStorage": ("Web API", "declare var localStorage: Storage", "浏览器持久化键值存储（getItem/setItem/removeItem）。", "localStorage.setItem('theme', 'dark');"),
        "addEventListener": ("DOM 方法", "addEventListener(type: string, listener: EventListener, options?): void", "为 DOM 元素或全局对象注册事件监听器。", "btn.addEventListener('click', handleClick);"),
        "querySelector": ("DOM 方法", "querySelector(selectors: string): Element | null", "返回匹配 CSS 选择器的第一个元素。", "document.querySelector('.nav-item.active');"),
        "querySelectorAll": ("DOM 方法", "querySelectorAll(selectors: string): NodeListOf<Element>", "返回匹配 CSS 选择器的所有元素列表。", "el.querySelectorAll('[data-sym]');"),
        "getElementById": ("DOM 方法", "getElementById(elementId: string): HTMLElement | null", "按 ID 快速获取 DOM 元素。", "document.getElementById('toast');"),
        "map": ("Array 方法", "Array<T>.map<U>(callbackfn: (value: T, index: number) => U): U[]", "对数组每项应用映射函数并返回新数组。", "items.map(i => i.name);"),
        "filter": ("Array 方法", "Array<T>.filter(predicate: (value: T) => boolean): T[]", "筛选满足条件的数组元素并返回新数组。", "items.filter(i => i.online);"),
        "reduce": ("Array 方法", "Array<T>.reduce<U>(callbackfn: (acc: U, cur: T) => U, initialValue: U): U", "将数组归约为单个累计值。", "nums.reduce((a, b) => a + b, 0);"),
        "forEach": ("Array 方法", "Array<T>.forEach(callbackfn: (value: T, index: number) => void): void", "依次对数组每个元素执行回调函数。", "list.forEach(item => render(item));"),
        "find": ("Array 方法", "Array<T>.find(predicate: (value: T) => boolean): T | undefined", "返回数组中第一个满足条件的项。", "nodes.find(n => n.id === id);"),
        "some": ("Array 方法", "Array<T>.some(predicate: (value: T) => boolean): boolean", "判断数组中是否至少有一项满足条件。", "roots.some(r => r.id === prev);"),
        "every": ("Array 方法", "Array<T>.every(predicate: (value: T) => boolean): boolean", "判断数组中是否所有项都满足条件。", "items.every(x => x.ok);"),
        "includes": ("原型方法", "Array/String.prototype.includes(searchElement, fromIndex?): boolean", "判断数组或字符串是否包含指定元素/子串。", "os.includes('mac');"),
        "slice": ("原型方法", "Array/String.prototype.slice(start?, end?)", "提取数组或字符串的浅拷贝片段（不修改原对象）。", "text.slice(0, 100);"),
        "splice": ("Array 方法", "Array<T>.splice(start: number, deleteCount?, ...items): T[]", "就地删除或替换数组元素并返回被删元素。", "tabs.splice(idx, 1);"),
        "push": ("Array 方法", "Array<T>.push(...items: T[]): number", "向数组末尾追加一个或多个元素并返回新长度。", "results.push(item);"),
        "pop": ("Array 方法", "Array<T>.pop(): T | undefined", "移除并返回数组最后一个元素。", "stack.pop();"),
        "sort": ("Array 方法", "Array<T>.sort(compareFn?: (a: T, b: T) => number): this", "就地对数组元素排序并返回原数组引用。", "items.sort((a, b) => a.name.localeCompare(b.name));"),
        "join": ("Array 方法", "Array<T>.join(separator?: string): string", "用分隔符将数组所有元素拼接为字符串。", "html.join('');"),
        "split": ("String 方法", "String.prototype.split(separator, limit?): string[]", "按分隔符将字符串拆分为子串数组。", "path.split('/');"),
        "trim": ("String 方法", "String.prototype.trim(): string", "移除字符串首尾空白字符。", "input.value.trim();"),
        "toLowerCase": ("String 方法", "String.prototype.toLowerCase(): string", "将字符串转换为小写副本。", "name.toLowerCase();"),
        "toUpperCase": ("String 方法", "String.prototype.toUpperCase(): string", "将字符串转换为大写副本。", "ext.toUpperCase();"),
        "replace": ("String 方法", "String.prototype.replace(pattern, replacement): string", "替换字符串中匹配的子串或正则。", "url.replace(/^https?:\\/\\//, '');"),
        "replaceAll": ("String 方法", "String.prototype.replaceAll(pattern, replacement): string", "替换字符串中所有匹配的子串。", "str.replaceAll('&', '&amp;');"),
        "startsWith": ("String 方法", "String.prototype.startsWith(searchString, position?): boolean", "判断字符串是否以指定前缀开头。", "path.startsWith('/api/');"),
        "endsWith": ("String 方法", "String.prototype.endsWith(searchString, endPosition?): boolean", "判断字符串是否以指定后缀结尾。", "name.endsWith('.py');"),
        "closest": ("DOM 方法", "Element.closest(selectors: string): Element | null", "从当前元素向上查找最近匹配 CSS 选择器的祖先元素。", "span.closest('tr');"),
        "getAttribute": ("DOM 方法", "Element.getAttribute(qualifiedName: string): string | null", "获取元素指定 HTML 属性的值。", "el.getAttribute('data-sym');"),
        "setAttribute": ("DOM 方法", "Element.setAttribute(qualifiedName: string, value: string): void", "设置元素指定 HTML 属性的值。", "svg.setAttribute('viewBox', '0 0 800 500');"),
        "scrollIntoView": ("DOM 方法", "Element.scrollIntoView(options?): void", "滚动容器使当前元素进入可视区域。", "row.scrollIntoView({ behavior: 'smooth', block: 'center' });"),
        "then": ("Promise 方法", "Promise<T>.then(onfulfilled?, onrejected?): Promise", "注册 Promise 完成或拒绝后的回调。", "fetch(url).then(r => r.json());"),
        "async": ("关键字", "async function name() { ... } / async () => { ... }", "声明异步函数，其返回值自动包装为 Promise。", "async function load() { return await fetch(url); }"),
        "await": ("关键字", "const val = await promise", "在 async 函数内暂停执行并等待 Promise 解析结果。", "const res = await fetch('/api/files');"),
        "function": ("关键字", "function name(params) { ... }", "声明具名或匿名函数。", "function sum(a, b) { return a + b; }"),
        "const": ("关键字", "const name = value", "声明块级作用域的只读绑定常量。", "const PORT = 8765;"),
        "let": ("关键字", "let name = value", "声明块级作用域的可变变量。", "let count = 0;"),
        "var": ("关键字", "var name = value", "声明函数作用域变量（会变量提升）。", "var legacy = true;"),
        "class": ("关键字", "class Name [extends Base] { constructor() {} }", "定义 ES6 类及其构造器与原型方法。", "class Store { constructor() {} }"),
        "return": ("关键字", "return [expression];", "终止函数执行并返回结果。", "return ok;"),
        "export": ("关键字", "export [default] declaration", "从 ES 模块导出函数、类或常量。", "export function init() {}"),
        "import": ("关键字", "import { name } from 'module'", "从其他 ES 模块导入绑定。", "import fs from 'node:fs';"),
        "new": ("关键字", "new Constructor(...args)", "创建类或构造函数的新实例。", "new URL(href);"),
        "typeof": ("关键字", "typeof operand", "返回操作数的数据类型字符串（'string'/'number'/'object' 等）。", "if (typeof x === 'string') {}"),
        "try": ("关键字", "try { ... } catch (err) { ... } finally { ... }", "捕获并处理同步或 await 抛出的异常。", "try { JSON.parse(s); } catch (e) {}"),
        "catch": ("关键字", "catch (err) { ... }", "处理 try 块中抛出的异常。", "catch (err) { console.error(err); }"),
        "throw": ("关键字", "throw expression;", "主动抛出异常对象。", "throw new Error('Not Found');"),
        "if": ("关键字", "if (condition) { ... } else { ... }", "条件分支控制语句。", "if (ok) { run(); }"),
        "for": ("关键字", "for (init; cond; step) / for (const x of iter)", "循环语句，支持计数循环、for...of 迭代与 for...in 枚举。", "for (const item of items) {}"),
        "while": ("关键字", "while (condition) { ... }", "条件为真时持续循环执行。", "while (queue.length) { queue.shift(); }"),
        "switch": ("关键字", "switch (expr) { case v: ... default: ... }", "多分支值匹配控制语句。", "switch (mode) { case 'list': break; }"),
    },
    "c": {
        "printf": ("标准库函数", "int printf(const char *restrict format, ...);", "按格式字符串输出内容到标准输出（<stdio.h>）。", "printf(\"hello %s: %d\\n\", name, count);"),
        "fprintf": ("标准库函数", "int fprintf(FILE *restrict stream, const char *restrict format, ...);", "按格式字符串输出到指定文件流（如 stderr）。", "fprintf(stderr, \"error: %d\\n\", code);"),
        "snprintf": ("标准库函数", "int snprintf(char *str, size_t size, const char *format, ...);", "安全地将格式化文本写入定长缓冲区，防止缓冲区溢出。", "snprintf(buf, sizeof(buf), \"%s:%d\", host, port);"),
        "scanf": ("标准库函数", "int scanf(const char *restrict format, ...);", "从标准输入按格式解析数据（<stdio.h>）。", "scanf(\"%d\", &n);"),
        "fopen": ("标准库函数", "FILE *fopen(const char *pathname, const char *mode);", "以指定模式（r/w/rb/wb/a）打开文件并返回 FILE 指针。", "FILE *fp = fopen(\"data.bin\", \"rb\");"),
        "fclose": ("标准库函数", "int fclose(FILE *stream);", "刷新缓冲并关闭文件流。", "fclose(fp);"),
        "fread": ("标准库函数", "size_t fread(void *ptr, size_t size, size_t nmemb, FILE *stream);", "从文件流读取二进制数据块。", "size_t n = fread(buf, 1, sizeof(buf), fp);"),
        "fwrite": ("标准库函数", "size_t fwrite(const void *ptr, size_t size, size_t nmemb, FILE *stream);", "向文件流写入二进制数据块。", "fwrite(buf, 1, len, fp);"),
        "malloc": ("标准库函数", "void *malloc(size_t size);", "在堆上分配指定字节数的未初始化内存（<stdlib.h>）。", "char *p = (char *)malloc(1024);"),
        "calloc": ("标准库函数", "void *calloc(size_t nmemb, size_t size);", "分配并清零 nmemb * size 字节的堆内存。", "int *arr = (int *)calloc(n, sizeof(int));"),
        "realloc": ("标准库函数", "void *realloc(void *ptr, size_t size);", "调整已分配堆内存块的大小。", "buf = realloc(buf, new_cap);"),
        "free": ("标准库函数", "void free(void *ptr);", "释放由 malloc/calloc/realloc 分配的堆内存。", "free(p); p = NULL;"),
        "memcpy": ("标准库函数", "void *memcpy(void *dest, const void *src, size_t n);", "拷贝 n 字节非重叠内存区域（<string.h>）。", "memcpy(dst, src, len);"),
        "memmove": ("标准库函数", "void *memmove(void *dest, const void *src, size_t n);", "拷贝 n 字节内存，安全支持源与目标区域重叠。", "memmove(buf + 1, buf, len);"),
        "memset": ("标准库函数", "void *memset(void *s, int c, size_t n);", "用指定字节值填充前 n 字节内存。", "memset(&cfg, 0, sizeof(cfg));"),
        "strlen": ("标准库函数", "size_t strlen(const char *s);", "计算以 '\\0' 结尾的字符串长度（不含终止符）。", "size_t len = strlen(path);"),
        "strcmp": ("标准库函数", "int strcmp(const char *s1, const char *s2);", "按字典序比较两个 C 字符串，相等返回 0。", "if (strcmp(a, b) == 0) {}"),
        "strncmp": ("标准库函数", "int strncmp(const char *s1, const char *s2, size_t n);", "比较两个字符串的前 n 个字符。", "if (strncmp(s, \"http\", 4) == 0) {}"),
        "sizeof": ("关键字/运算符", "sizeof(type) / sizeof expr", "编译期计算类型或表达式占用的字节数（返回 size_t）。", "size_t n = sizeof(arr) / sizeof(arr[0]);"),
        "struct": ("关键字", "struct Name { field_type field; };", "定义复合数据结构类型。", "struct Point { int x; int y; };"),
        "typedef": ("关键字", "typedef ExistingType AliasName;", "为已有类型定义别名。", "typedef unsigned long u64;"),
        "enum": ("关键字", "enum Name { ITEM_A = 0, ITEM_B };", "定义整数枚举常量类型。", "enum State { IDLE, RUNNING };"),
        "const": ("关键字", "const T name = value;", "声明不可修改的只读变量或指针限定符。", "const char *msg = \"ok\";"),
        "static": ("关键字", "static T name;", "限定符号仅当前编译单元可见，或延长局部变量的生命周期至整个程序。", "static int counter = 0;"),
        "return": ("关键字", "return [expr];", "退出当前函数并返回结果。", "return 0;"),
        "vector": ("C++ STL", "template<class T> class std::vector;", "动态连续数组容器（push_back/size/reserve/clear，<vector>）。", "std::vector<int> v = {1, 2, 3};"),
        "string": ("C++ STL", "class std::string;", "C++ 标准动态字符串类（size/substr/find/c_str，<string>）。", "std::string s = \"hello\";"),
        "cout": ("C++ STL", "extern std::ostream std::cout;", "C++ 标准输出流对象（<iostream>）。", "std::cout << \"ok\" << std::endl;"),
        "unique_ptr": ("C++ STL", "template<class T> class std::unique_ptr;", "独占所有权的 RAII 智能指针（<memory>）。", "auto p = std::make_unique<Node>();"),
        "shared_ptr": ("C++ STL", "template<class T> class std::shared_ptr;", "引用计数共享所有权智能指针（<memory>）。", "auto p = std::make_shared<Config>();"),
    },
    "go": {
        "make": ("内置函数", "func make(t Type, size ...IntegerType) Type", "分配并初始化 slice、map 或 chan（区别于 new，返回初始化后的值本身）。", "ch := make(chan int, 16)\nm := make(map[string]int)"),
        "new": ("内置函数", "func new(Type) *Type", "为类型分配零值内存并返回指向它的指针。", "p := new(bytes.Buffer)"),
        "len": ("内置函数", "func len(v Type) int", "返回数组、切片、map、字符串或通道当前元素长度。", "n := len(items)"),
        "cap": ("内置函数", "func cap(v Type) int", "返回数组、切片或通道的底层容量。", "c := cap(buf)"),
        "append": ("内置函数", "func append(slice []Type, elems ...Type) []Type", "向切片末尾追加元素，容量不足时自动扩容并返回新切片。", "s = append(s, item)"),
        "copy": ("内置函数", "func copy(dst, src []Type) int", "将 src 切片元素拷贝到 dst，返回实际拷贝数量。", "n := copy(dst, src)"),
        "delete": ("内置函数", "func delete(m map[Type]Type1, key Type)", "从 map 中删除指定键；键不存在时安全无操作。", "delete(sessions, sid)"),
        "close": ("内置函数", "func close(c chan<- Type)", "关闭通道，通知所有接收方不再有新数据发送。", "close(done)"),
        "panic": ("内置函数", "func panic(v any)", "触发运行时恐慌，展开调用栈并依次执行 defer。", "panic(\"unreachable state\")"),
        "recover": ("内置函数", "func recover() any", "在 defer 函数内捕获 panic 值并恢复正常执行流。", "defer func() { if r := recover(); r != nil {} }()"),
        "go": ("关键字", "go funcCall()", "启动新的轻量级 Goroutine 并发执行函数调用。", "go handleConn(conn)"),
        "defer": ("关键字", "defer funcCall()", "延迟到外层函数返回前按 LIFO 顺序执行（常用于释放锁/关闭文件）。", "defer f.Close()"),
        "chan": ("关键字", "chan T / <-chan T / chan<- T", "声明 Goroutine 间通信与同步的类型化通道。", "jobs := make(chan Job)"),
        "select": ("关键字", "select { case v := <-ch: ... default: ... }", "多路复用监听多个通道的收发就绪事件。", "select { case <-ctx.Done(): return }"),
        "func": ("关键字", "func [receiver] Name(params) (results) { ... }", "定义函数或类型方法。", "func (s *Server) Start() error { return nil }"),
        "type": ("关键字", "type Name UnderlyingType", "定义新类型（struct/interface 等）或类型别名。", "type Handler func(w http.ResponseWriter, r *http.Request)"),
        "struct": ("关键字", "struct { Field Type `tag` }", "定义聚合结构体类型。", "type User struct { ID int `json:\"id\"` }"),
        "interface": ("关键字", "interface { Method() error }", "定义方法集合接口，Go 中通过隐式实现满足接口。", "type Reader interface { Read(p []byte) (int, error) }"),
        "range": ("关键字", "for k, v := range collection { ... }", "迭代切片、数组、字符串、map 或通道。", "for i, v := range list { fmt.Println(i, v) }"),
        "fmt": ("标准库包", "import \"fmt\"", "格式化 I/O 包（Println/Printf/Sprintf/Errorf）。", "fmt.Printf(\"%s: %d\\n\", k, v)"),
        "Println": ("标准库函数", "func fmt.Println(a ...any) (n int, err error)", "打印参数并追加换行符到标准输出。", "fmt.Println(\"server started\")"),
        "Printf": ("标准库函数", "func fmt.Printf(format string, a ...any) (n int, err error)", "按格式占位符输出到标准输出。", "fmt.Printf(\"port=%d\\n\", port)"),
        "Sprintf": ("标准库函数", "func fmt.Sprintf(format string, a ...any) string", "按格式占位符生成并返回字符串。", "addr := fmt.Sprintf(\"%s:%d\", host, port)"),
        "Errorf": ("标准库函数", "func fmt.Errorf(format string, a ...any) error", "格式化构造 error（支持 %w 包装底层错误）。", "return fmt.Errorf(\"open failed: %w\", err)"),
    },
    "rust": {
        "println": ("内置宏", "macro_rules! println!($($arg:tt)*)", "格式化输出文本到标准输出并换行。", "println!(\"host={}\", host);"),
        "print": ("内置宏", "macro_rules! print!($($arg:tt)*)", "格式化输出文本到标准输出（不换行）。", "print!(\"> \");"),
        "eprintln": ("内置宏", "macro_rules! eprintln!($($arg:tt)*)", "格式化输出文本到标准错误流并换行。", "eprintln!(\"err: {e}\");"),
        "format": ("内置宏", "macro_rules! format!($($arg:tt)*) -> String", "格式化构造并返回新的 String。", "let s = format!(\"{host}:{port}\");"),
        "vec": ("内置宏", "macro_rules! vec![elem; n] -> Vec<T>", "便捷创建包含初始元素的 Vec<T>。", "let v = vec![1, 2, 3];"),
        "panic": ("内置宏", "macro_rules! panic!($($arg:tt)*) -> !", "触发当前线程不可恢复错误并展开栈。", "panic!(\"invalid config\");"),
        "Option": ("标准库枚举", "pub enum Option<T> { None, Some(T) }", "表示可能存在值（Some）或缺失（None）的可选类型。", "fn find(id: u64) -> Option<User>"),
        "Result": ("标准库枚举", "pub enum Result<T, E> { Ok(T), Err(E) }", "表示操作成功（Ok）或失败错误（Err）的返回值类型。", "fn read() -> Result<String, io::Error>"),
        "Some": ("枚举变体", "Option::Some(T)", "Option 中表示存在值的变体。", "Some(42)"),
        "None": ("枚举变体", "Option::None", "Option 中表示无值的变体。", "None"),
        "Ok": ("枚举变体", "Result::Ok(T)", "Result 中表示成功的变体。", "Ok(data)"),
        "Err": ("枚举变体", "Result::Err(E)", "Result 中表示失败错误的变体。", "Err(e)"),
        "Vec": ("标准库集合", "pub struct Vec<T>", "堆分配可增长连续数组容器。", "let mut list: Vec<String> = Vec::new();"),
        "String": ("标准库类型", "pub struct String", "UTF-8 编码的堆分配可增长字符串。", "let s = String::from(\"hello\");"),
        "HashMap": ("标准库集合", "pub struct std::collections::HashMap<K, V>", "哈希表键值对集合。", "let mut m = HashMap::new();\nm.insert(\"k\", 1);"),
        "unwrap": ("常用方法", "pub fn unwrap(self) -> T", "取出 Option/Result 中的值；若为 None/Err 则触发 panic。", "let cfg = load().unwrap();"),
        "expect": ("常用方法", "pub fn expect(self, msg: &str) -> T", "取出值；若为 None/Err 则附带自定义提示信息 panic。", "let cfg = load().expect(\"missing config\");"),
        "fn": ("关键字", "fn name(params) -> RetType { ... }", "定义函数或方法。", "pub fn add(a: i32, b: i32) -> i32 { a + b }"),
        "let": ("关键字", "let [mut] pat[: Type] = expr;", "声明不可变（或 mut 可变）局部变量绑定。", "let mut count = 0;"),
        "match": ("关键字", "match expr { pat => arm, _ => fallback }", "穷尽式模式匹配表达式。", "match res { Ok(v) => v, Err(_) => 0 }"),
        "impl": ("关键字", "impl [Trait for] Type { ... }", "为类型实现固有方法或 Trait。", "impl User { pub fn name(&self) -> &str { &self.name } }"),
        "struct": ("关键字", "struct Name { field: Type }", "定义结构体类型。", "pub struct Point { pub x: f64, pub y: f64 }"),
        "trait": ("关键字", "trait Name { fn method(&self); }", "定义共享行为接口（Trait）。", "pub trait Summary { fn summarize(&self) -> String; }"),
        "async": ("关键字", "async fn name() -> T / async { ... }", "定义返回 Future 的异步函数或异步代码块。", "async fn fetch() -> Result<String, Error>"),
        "await": ("关键字", "future.await", "在 async 上下文中轮询等待 Future 完成。", "let body = req.send().await?;"),
    },
    "java": {
        "System": ("标准库类", "public final class java.lang.System", "系统级工具类（out/err/in、currentTimeMillis、getenv、arraycopy）。", "System.out.println(\"ready\");"),
        "String": ("标准库类", "public final class java.lang.String", "不可变 UTF-16 字符串类。", "String s = String.format(\"%s:%d\", host, port);"),
        "List": ("标准库接口", "public interface java.util.List<E>", "有序集合接口（常用实现 ArrayList/LinkedList）。", "List<String> names = List.of(\"a\", \"b\");"),
        "Map": ("标准库接口", "public interface java.util.Map<K, V>", "键值对映射接口（常用实现 HashMap/ConcurrentHashMap）。", "Map<String, Integer> m = new HashMap<>();"),
        "Optional": ("标准库类", "public final class java.util.Optional<T>", "避免空指针的可选值容器（ofNullable/orElse/map）。", "Optional.ofNullable(v).orElse(\"default\");"),
        "Stream": ("标准库接口", "public interface java.util.stream.Stream<T>", "函数式数据流管道（filter/map/collect/reduce）。", "list.stream().filter(Objects::nonNull).toList();"),
        "println": ("标准库方法", "public void PrintStream.println(Object x)", "输出对象并换行到标准输出流。", "System.out.println(result);"),
        "class": ("关键字", "public class Name extends Base implements Iface { }", "声明类类型。", "public class App {}"),
        "interface": ("关键字", "public interface Name { }", "声明抽象接口类型。", "public interface Store { void save(); }"),
        "record": ("关键字", "public record Name(Type field) {}", "声明不可变数据载体类（Java 16+）。", "public record Point(int x, int y) {}"),
        "synchronized": ("关键字", "synchronized (lock) { ... }", "互斥锁关键字，保证代码块或方法线程安全。", "synchronized (this) { count++; }"),
    },
    "csharp": {
        "Console": ("标准库类", "public static class System.Console", "标准输入输出与控制台交互类（WriteLine/ReadLine）。", "Console.WriteLine(\"ready\");"),
        "WriteLine": ("标准库方法", "public static void Console.WriteLine(string? value)", "向标准输出写入一行文本。", "Console.WriteLine($\"port={port}\");"),
        "Task": ("标准库类", "public class System.Threading.Tasks.Task<TResult>", "表示异步操作的核心类型（Run/WhenAll/Delay）。", "await Task.Delay(500);"),
        "List": ("标准库类", "public class System.Collections.Generic.List<T>", "动态数组泛型集合。", "var items = new List<string>();"),
        "Dictionary": ("标准库类", "public class System.Collections.Generic.Dictionary<TKey, TValue>", "泛型哈希键值对集合。", "var map = new Dictionary<string, int>();"),
        "async": ("关键字", "public async Task<T> NameAsync()", "标记异步方法以允许使用 await。", "async Task RunAsync() => await Task.Yield();"),
        "await": ("关键字", "var res = await task;", "异步等待 Task 完成并解包结果。", "var html = await client.GetStringAsync(url);"),
        "var": ("关键字", "var name = expr;", "由编译器根据初始化表达式隐式推断局部变量类型。", "var count = items.Count;"),
        "using": ("关键字", "using Namespace; / using var res = ...;", "导入命名空间，或在作用域结束时自动调用 Dispose()。", "using var stream = File.OpenRead(path);"),
    },
    "kotlin": {
        "println": ("标准库函数", "public fun println(message: Any?)", "打印消息并换行到标准输出。", "println(\"hello $name\")"),
        "listOf": ("标准库函数", "public fun <T> listOf(vararg elements: T): List<T>", "创建只读列表。", "val xs = listOf(1, 2, 3)"),
        "mapOf": ("标准库函数", "public fun <K, V> mapOf(vararg pairs: Pair<K, V>): Map<K, V>", "创建只读键值对映射。", "val m = mapOf(\"a\" to 1)"),
        "let": ("作用域函数", "inline fun <T, R> T.let(block: (T) -> R): R", "将对象作为 it 传入 lambda 并返回 lambda 结果（常用于空安全调用）。", "user?.let { println(it.name) }"),
        "apply": ("作用域函数", "inline fun <T> T.apply(block: T.() -> Unit): T", "在对象上下文中配置属性并返回对象自身。", "Config().apply { port = 8765 }"),
        "fun": ("关键字", "fun name(param: Type): ReturnType", "声明函数或扩展函数。", "fun add(a: Int, b: Int) = a + b"),
        "val": ("关键字", "val name: Type = value", "声明只读不可变引用。", "val port = 8765"),
        "var": ("关键字", "var name: Type = value", "声明可变引用。", "var count = 0"),
        "suspend": ("关键字", "suspend fun name()", "声明可在协程中挂起执行的挂起函数。", "suspend fun fetch(): String"),
        "when": ("关键字", "when (x) { 1 -> ... else -> ... }", "Kotlin 强大的模式匹配分支表达式。", "when (code) { 200 -> \"OK\" else -> \"ERR\" }"),
    },
    "swift": {
        "print": ("标准库函数", "func print(_ items: Any..., separator: String = \" \", terminator: String = \"\\n\")", "输出值到标准输出。", "print(\"ready\", port)"),
        "guard": ("关键字", "guard condition else { return }", "提前退出守卫语句，条件不满足时必须退出当前作用域。", "guard let url = URL(string: raw) else { return }"),
        "defer": ("关键字", "defer { cleanup() }", "在退出当前作用域前必定执行的清理代码块。", "defer { file.close() }"),
        "func": ("关键字", "func name(label param: Type) throws -> ReturnType", "定义函数或方法。", "func greet(_ name: String) -> String { \"Hi \\(name)\" }"),
        "struct": ("关键字", "struct Name: Protocol { ... }", "定义值语义结构体类型。", "struct Point { var x: Double; var y: Double }"),
        "class": ("关键字", "class Name: SuperClass { ... }", "定义引用语义类类型。", "final class AppDelegate: NSObject {}"),
        "actor": ("关键字", "actor Name { ... }", "具备数据隔离能力的并发引用类型。", "actor Cache { var items: [String: Data] = [:] }"),
        "let": ("关键字", "let name: Type = value", "声明不可变常量。", "let host = \"127.0.0.1\""),
        "var": ("关键字", "var name: Type = value", "声明可变变量。", "var isLoading = false"),
        "Task": ("并发类型", "struct Task<Success, Failure>", "创建并管理异步并发任务。", "Task { await load() }"),
    },
    "ruby": {
        "puts": ("内核方法", "Kernel#puts(*objs) -> nil", "输出每个对象并附加换行符。", "puts 'hello world'"),
        "print": ("内核方法", "Kernel#print(*objs) -> nil", "输出对象但不自动换行。", "print 'loading...'"),
        "require": ("内核方法", "Kernel#require(name) -> true | false", "加载指定库或文件（同一文件仅加载一次）。", "require 'json'"),
        "attr_accessor": ("模块宏", "Module#attr_accessor(*symbols)", "自动生成实例变量的 getter 与 setter 方法。", "attr_accessor :name, :port"),
        "def": ("关键字", "def method_name(args) ... end", "定义方法。", "def greet(name)\n  \"Hi #{name}\"\nend"),
        "class": ("关键字", "class Name < Base ... end", "定义类。", "class User < ActiveRecord::Base\nend"),
        "module": ("关键字", "module Name ... end", "定义命名空间或 Mixin 模块。", "module Utils; end"),
        "yield": ("关键字", "yield(*args)", "调用传递给当前方法的匿名代码块（block）。", "def wrap; yield; end"),
    },
    "php": {
        "echo": ("语言结构", "echo string ...$expressions: void", "输出一个或多个字符串到响应流。", "echo \"Hello, $name\\n\";"),
        "var_dump": ("内置函数", "var_dump(mixed $value, mixed ...$values): void", "打印变量的类型与完整结构，用于调试。", "var_dump($payload);"),
        "isset": ("语言结构", "isset(mixed $var, mixed ...$vars): bool", "检测变量是否已声明且不为 null。", "if (isset($_GET['root'])) {}"),
        "empty": ("语言结构", "empty(mixed $var): bool", "判断变量是否为空（null/''/0/[]/false）。", "if (empty($items)) return;"),
        "count": ("内置函数", "count(Countable|array $value): int", "返回数组或可计数对象的元素个数。", "$n = count($rows);"),
        "json_encode": ("内置函数", "json_encode(mixed $value, int $flags = 0): string|false", "将 PHP 值序列化为 JSON 字符串。", "echo json_encode($data, JSON_UNESCAPED_UNICODE);"),
        "json_decode": ("内置函数", "json_decode(string $json, ?bool $associative = null): mixed", "将 JSON 字符串解码为 PHP 对象或关联数组。", "$arr = json_decode($raw, true);"),
        "array_map": ("内置函数", "array_map(?callable $callback, array $array): array", "对数组每个元素应用回调函数并返回新数组。", "$names = array_map(fn($x) => $x['name'], $rows);"),
        "explode": ("内置函数", "explode(string $separator, string $string): array", "按分隔符将字符串拆分为数组。", "$parts = explode('/', $path);"),
        "implode": ("内置函数", "implode(string $separator, array $array): string", "用分隔符将数组元素拼接为字符串。", "$joined = implode(',', $ids);"),
        "function": ("关键字", "function name(Type $param): ReturnType { }", "声明函数或类方法。", "function add(int $a, int $b): int { return $a + $b; }"),
    },
    "shell": {
        "echo": ("Shell 内置", "echo [-n|-e] [string ...]", "向标准输出打印一行文本。", "echo \"status: $status\""),
        "printf": ("Shell 内置", "printf format [arguments ...]", "按格式字符串精准输出文本（比 echo 更具可移植性）。", "printf '%s: %d\\n' \"$name\" \"$count\""),
        "cd": ("Shell 内置", "cd [dir]", "切换当前工作目录；省略参数时切换到 $HOME。", "cd \"$(dirname \"$0\")\""),
        "pwd": ("Shell 内置", "pwd [-P|-L]", "打印当前工作目录的绝对路径。", "pwd -P"),
        "export": ("Shell 内置", "export NAME=value", "将变量导出到环境变量，使子进程可继承。", "export PATH=\"/usr/local/bin:$PATH\""),
        "local": ("Shell 内置", "local NAME=value", "在 Shell 函数内声明局部变量，避免污染全局作用域。", "local target=\"$1\""),
        "set": ("Shell 内置", "set [-e|-u|-o pipefail]", "配置 Shell 运行选项或位置参数（set -euo pipefail 为安全脚本标配）。", "set -euo pipefail"),
        "source": ("Shell 内置", "source filename [arguments]", "在当前 Shell 进程中读取并执行脚本（保留变量与函数）。", "source ~/.zshrc"),
        "exec": ("Shell 内置", "exec command [args ...]", "用目标进程直接替换当前 Shell 进程（不新建子进程，PID 不变）。", "exec python3 server.py"),
        "exit": ("Shell 内置", "exit [n]", "以指定退出码终止当前 Shell（0 表示成功，非 0 表示失败）。", "exit 0"),
        "trap": ("Shell 内置", "trap 'commands' SIGNAL ...", "捕获信号（EXIT/INT/TERM）并执行清理钩子。", "trap 'rm -f \"$tmp\"' EXIT"),
        "read": ("Shell 内置", "read [-r] [-p prompt] var", "从标准输入读取一行并赋值给变量（-r 禁止反斜杠转义）。", "while IFS= read -r line; do echo \"$line\"; done"),
        "grep": ("核心命令", "grep [-rnEiw] PATTERN [FILE...]", "按正则表达式在文件或输入流中搜索匹配行。", "grep -rn 'def ' server.py"),
        "awk": ("核心命令", "awk 'pattern { action }' [FILE...]", "按列/字段处理文本流与统计的编程语言工具。", "df -Pk | awk 'NR>1 {print $1, $6}'"),
        "sed": ("核心命令", "sed [-i] 's/old/new/g' [FILE...]", "流式文本替换与行编辑工具。", "sed -n '1,20p' config.json"),
        "find": ("核心命令", "find PATH [expression]", "递归按名称、类型、时间、大小查找文件并可执行动作。", "find . -name '*.py' -type f"),
        "xargs": ("核心命令", "xargs [-0|-n N|-P N] command", "将标准输入转换为命令参数列表并批量执行。", "find . -name '*.log' | xargs rm -f"),
        "curl": ("核心命令", "curl [-sSLf] [-X METHOD] [-H header] URL", "命令行 HTTP/HTTPS 数据传输客户端。", "curl -sS http://127.0.0.1:8765/api/overview"),
        "ssh": ("核心命令", "ssh [-p port] [-o opt] user@host [cmd]", "通过加密通道远程登录或在远端执行命令。", "ssh root@100.64.0.10 'uptime'"),
        "scp": ("核心命令", "scp [-r] src dst", "基于 SSH 在本地与远端之间安全拷贝文件。", "scp server.py root@100.64.0.10:/opt/tailscale-disk/"),
        "tar": ("核心命令", "tar [-czf|-xzf] archive.tar.gz [files]", "打包与解压缩归档文件。", "tar -czf backup.tar.gz ./web"),
        "chmod": ("核心命令", "chmod MODE FILE...", "修改文件或目录的读写执行权限。", "chmod +x start.sh"),
        "systemctl": ("系统命令", "systemctl [status|start|stop|restart|enable] unit", "Linux systemd 服务与守护进程管理命令。", "systemctl restart tailscale-disk-agent.service"),
        "journalctl": ("系统命令", "journalctl -u unit [-f|-n 50]", "查看 systemd 服务日志。", "journalctl -u tailscale-disk-agent -n 50"),
        "ps": ("系统命令", "ps [aux|-ef]", "查看当前系统运行进程快照。", "ps aux | grep python3"),
        "lsof": ("系统命令", "lsof [-nP -iTCP:PORT -sTCP:LISTEN]", "列出进程打开的文件与网络监听端口。", "lsof -nP -iTCP:8765 -sTCP:LISTEN"),
        "df": ("系统命令", "df [-h|-Pk]", "查看文件系统磁盘空间使用情况。", "df -h /"),
        "du": ("系统命令", "du [-sh|-sk] PATH", "统计目录或文件占用的磁盘空间。", "du -sh /opt/tailscale-disk"),
    },
    "sql": {
        "SELECT": ("SQL 查询", "SELECT [DISTINCT] col1, col2 FROM table [WHERE ...] [GROUP BY ...] [ORDER BY ...] [LIMIT n];", "从表或视图中检索指定列的数据行。", "SELECT id, name FROM users WHERE active = 1 LIMIT 20;"),
        "FROM": ("SQL 子句", "FROM table_name [AS alias]", "指定查询或删除操作的数据源表/视图。", "SELECT * FROM orders AS o;"),
        "WHERE": ("SQL 子句", "WHERE condition", "按布尔条件过滤记录行。", "WHERE status = 'ok' AND size > 0"),
        "JOIN": ("SQL 子句", "[INNER|LEFT|RIGHT|FULL] JOIN table ON cond", "按关联条件合并多张表的记录。", "SELECT u.name, o.total FROM users u LEFT JOIN orders o ON u.id = o.user_id;"),
        "GROUP": ("SQL 子句", "GROUP BY col1, col2 [HAVING agg_cond]", "按指定列分组以便结合聚合函数（COUNT/SUM/AVG）统计。", "SELECT os, COUNT(*) FROM devices GROUP BY os;"),
        "ORDER": ("SQL 子句", "ORDER BY col [ASC|DESC]", "对查询结果按指定列升序或降序排列。", "ORDER BY created_at DESC"),
        "INSERT": ("SQL 变更", "INSERT INTO table (col1, col2) VALUES (v1, v2);", "向数据表插入新行。", "INSERT INTO logs (msg) VALUES ('started');"),
        "UPDATE": ("SQL 变更", "UPDATE table SET col = val WHERE condition;", "更新满足条件的现有记录。", "UPDATE users SET online = 1 WHERE id = 42;"),
        "DELETE": ("SQL 变更", "DELETE FROM table WHERE condition;", "删除满足条件的记录行。", "DELETE FROM sessions WHERE expired = 1;"),
        "CREATE": ("SQL DDL", "CREATE [TABLE|VIEW|INDEX|FUNCTION] name (...);", "创建数据库表、视图、索引或存储函数。", "CREATE INDEX idx_users_ip ON users(tailscale_ip);"),
        "ALTER": ("SQL DDL", "ALTER TABLE name ADD|DROP|MODIFY COLUMN ...;", "修改已有表结构。", "ALTER TABLE users ADD COLUMN role TEXT;"),
        "DROP": ("SQL DDL", "DROP [TABLE|VIEW|INDEX] [IF EXISTS] name;", "删除数据库对象及其结构。", "DROP TABLE IF EXISTS temp_cache;"),
        "COUNT": ("聚合函数", "COUNT(* | [DISTINCT] expr) -> BIGINT", "统计分组内的记录行数或非 NULL 值个数。", "SELECT COUNT(*) FROM files;"),
        "SUM": ("聚合函数", "SUM(expr) -> NUMERIC", "计算数值列总和。", "SELECT SUM(size_bytes) FROM disks;"),
        "AVG": ("聚合函数", "AVG(expr) -> NUMERIC", "计算数值列平均值。", "SELECT AVG(latency_ms) FROM pings;"),
        "COALESCE": ("标量函数", "COALESCE(val1, val2, ...)", "返回参数列表中第一个非 NULL 的值。", "SELECT COALESCE(nickname, hostname) FROM devices;"),
        "WITH": ("SQL CTE", "WITH cte_name AS (SELECT ...) SELECT * FROM cte_name;", "定义公用表表达式（CTE），提升复杂查询可读性。", "WITH online_dev AS (SELECT * FROM devices WHERE online=1) SELECT * FROM online_dev;"),
        "EXPLAIN": ("SQL 诊断", "EXPLAIN [ANALYZE] query;", "查看数据库优化器生成的查询执行计划与索引使用情况。", "EXPLAIN SELECT * FROM files WHERE path = '/etc';"),
    },
}


def _format_stub(lang: str, sym: str, category: str, signature: str, summary: str, example: str) -> tuple[str, int]:
    """Build a readable, syntax-highlighted virtual stub file and return (content, signature_line)."""
    fname, _, comment = _LANG_STUB_META.get(lang, ("builtins.txt", "txt", "//"))
    lines = [
        f"{comment} [{lang.upper()}] {category} · {sym}  ({fname} 只读内置定义)",
        f"{comment} {'─' * 56}",
        "",
        signature,
        "",
    ]
    sig_line = 4
    if summary:
        lines.append(f"{comment} 说明:")
        for sline in summary.strip().splitlines()[:18]:
            lines.append(f"{comment}   {sline}")
        lines.append("")
    if example:
        lines.append(f"{comment} 示例:")
        for eline in example.strip().splitlines():
            lines.append(eline)
        lines.append("")
    return "\n".join(lines), sig_line


_PY_IMPORT_RE = re.compile(r"^\s*import\s+(.+)$")
_PY_FROM_RE = re.compile(r"^\s*from\s+([A-Za-z_][A-Za-z0-9_.]*)\s+import\s+(.+)$")


def _parse_py_imports(file_path: Path | None) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """Return (module_aliases, from_imports) from the first 250 lines of a Python file."""
    mod_aliases: dict[str, str] = {}
    from_imports: dict[str, tuple[str, str]] = {}
    if not file_path or not file_path.is_file():
        return mod_aliases, from_imports
    try:
        with file_path.open("r", encoding="utf-8", errors="ignore") as f:
            for idx, line in enumerate(f):
                if idx >= 250:
                    break
                m_imp = _PY_IMPORT_RE.match(line)
                if m_imp:
                    for part in m_imp.group(1).split("#", 1)[0].split(","):
                        toks = part.strip().split()
                        if len(toks) == 1 and toks[0]:
                            mod_aliases[toks[0].split(".")[0]] = toks[0].split(".")[0]
                        elif len(toks) == 3 and toks[1] == "as":
                            mod_aliases[toks[2]] = toks[0]
                    continue
                m_from = _PY_FROM_RE.match(line)
                if m_from:
                    mod = m_from.group(1)
                    rest = m_from.group(2).split("#", 1)[0].strip().strip("()")
                    for part in rest.split(","):
                        toks = part.strip().split()
                        if len(toks) == 1 and toks[0] and toks[0] != "*":
                            from_imports[toks[0]] = (mod, toks[0])
                        elif len(toks) == 3 and toks[1] == "as":
                            from_imports[toks[2]] = (mod, toks[0])
    except OSError:
        pass
    return mod_aliases, from_imports


def _inspect_py_object(display_name: str, obj: Any, stub_module: str = "builtins") -> dict[str, Any]:
    if inspect.ismodule(obj):
        cat = "标准库模块"
        sig_str = f"import {display_name}"
    elif isinstance(obj, type):
        cat = "内置异常" if issubclass(obj, BaseException) else ("内置类型" if stub_module == "builtins" else "标准库类")
        try:
            sig_str = f"class {display_name}{inspect.signature(obj)}:"
        except (ValueError, TypeError):
            sig_str = f"class {display_name}:"
    elif callable(obj):
        cat = "内置函数" if stub_module == "builtins" else "标准库函数"
        try:
            sig_str = f"def {display_name}{inspect.signature(obj)}:"
        except (ValueError, TypeError):
            sig_str = f"def {display_name}(*args, **kwargs):"
    else:
        cat = "内置常量" if stub_module == "builtins" else "标准库常量"
        sig_str = f"{display_name}: {type(obj).__name__} = {repr(obj)[:80]}"

    doc = inspect.getdoc(obj) or f"Python {cat} `{display_name}`。"
    summary = "\n".join(doc.splitlines()[:18])
    stub, sig_line = _format_stub("python", display_name, cat, sig_str, summary, "")
    return _pack_match("python", display_name, cat, sig_str, doc.splitlines()[0], stub, sig_line)


def _lookup_python_stdlib(sym: str, qual: str, file_path: Path | None) -> dict[str, Any] | None:
    stdlib_names = getattr(sys, "stdlib_module_names", frozenset())
    mod_aliases, from_imports = _parse_py_imports(file_path)

    candidates: list[tuple[str, list[str]]] = []
    if qual and "." in qual:
        parts = [p for p in qual.split(".") if p]
        if parts:
            root = mod_aliases.get(parts[0], parts[0])
            candidates.append((root, parts[1:]))
    if sym in from_imports:
        fmod, fattr = from_imports[sym]
        candidates.append((fmod, [fattr]))
    if sym in mod_aliases:
        candidates.append((mod_aliases[sym], []))
    if sym in stdlib_names:
        candidates.append((sym, []))

    for mod_name, attrs in candidates:
        top_pkg = mod_name.split(".")[0]
        if top_pkg not in stdlib_names:
            continue
        try:
            obj: Any = importlib.import_module(mod_name)
            cur_mod = mod_name
            for attr in attrs:
                if hasattr(obj, attr):
                    obj = getattr(obj, attr)
                else:
                    submod = f"{cur_mod}.{attr}"
                    obj = importlib.import_module(submod)
                    cur_mod = submod
            display = f"{mod_name}.{'.'.join(attrs)}" if attrs else mod_name
            return _inspect_py_object(display, obj, stub_module=mod_name)
        except Exception:
            continue
    return None


_PY_BUILTIN_METHOD_TYPES: tuple[type, ...] = (
    str,
    list,
    dict,
    set,
    bytes,
    bytearray,
    tuple,
    Path,
    re.Pattern,
    re.Match,
    py_io.TextIOWrapper,
    py_datetime.datetime,
    py_subprocess.Popen,
)


def _lookup_python_builtin_method(sym: str) -> dict[str, Any] | None:
    if sym.startswith("_"):
        return None
    for cls in _PY_BUILTIN_METHOD_TYPES:
        attr = getattr(cls, sym, None)
        if attr is not None and callable(attr):
            return _inspect_py_object(f"{cls.__name__}.{sym}", attr, stub_module=cls.__name__)
    return None


def _lookup_python_builtin(sym: str, qual: str = "", file_path: Path | None = None) -> dict[str, Any] | None:
    if qual and "." in qual:
        std_hit = _lookup_python_stdlib(sym, qual, file_path)
        if std_hit:
            return std_hit
        meth_hit = _lookup_python_builtin_method(sym)
        if meth_hit:
            return meth_hit

    if sym in _PYTHON_EXTRA:
        cat, sig, summary, example = _PYTHON_EXTRA[sym]
        stub, sig_line = _format_stub("python", sym, cat, sig, summary, example)
        return _pack_match("python", sym, cat, sig, summary, stub, sig_line)

    obj = getattr(py_builtins, sym, None)
    if obj is not None:
        return _inspect_py_object(sym, obj, stub_module="builtins")

    std_hit = _lookup_python_stdlib(sym, qual, file_path)
    if std_hit:
        return std_hit

    meth_hit = _lookup_python_builtin_method(sym)
    if meth_hit:
        return meth_hit

    if py_keyword.iskeyword(sym):
        cat = "关键字"
        sig_str = f"{sym}"
        summary = f"Python 语言保留关键字 `{sym}`。"
        stub, sig_line = _format_stub("python", sym, cat, sig_str, summary, "")
        return _pack_match("python", sym, cat, sig_str, summary, stub, sig_line)
    return None


def _pack_match(
    lang: str,
    sym: str,
    category: str,
    signature: str,
    summary: str,
    stub: str,
    sig_line: int,
) -> dict[str, Any]:
    fname, ext, _ = _LANG_STUB_META.get(lang, ("builtins.txt", "txt", "//"))
    safe_sym = re.sub(r"[^A-Za-z0-9_.-]+", "_", sym)
    return {
        "path": f"@builtin/{lang}/{safe_sym}.{ext}",
        "name": f"{fname} · {sym}",
        "line": sig_line,
        "kind": "builtin",
        "preview": signature[:140],
        "builtin": {
            "lang": lang,
            "ext": ext,
            "symbol": sym,
            "category": category,
            "signature": signature,
            "summary": summary,
            "stub": stub,
        },
    }


def find_builtin_definition(
    sym: str,
    lang: str,
    qual: str = "",
    current_file_path: Path | None = None,
) -> dict[str, Any] | None:
    """Return a virtual definition match for a built-in command/function/stdlib symbol in `lang`."""
    clean = (sym or "").strip().lstrip("$")
    clean_qual = (qual or "").strip().lstrip("$")
    if not clean:
        return None

    if lang == "python":
        return _lookup_python_builtin(clean, clean_qual, current_file_path)

    table = _LANG_BUILTINS.get(lang)
    if not table:
        return None

    lookup_key = clean.upper() if lang == "sql" else clean
    entry = table.get(clean_qual) or table.get(lookup_key)
    if not entry and clean_qual:
        parts = [p for p in re.split(r"\?\.|\.|::|->", clean_qual) if p]
        if len(parts) >= 2:
            for parent in (parts[0], parts[-2]):
                entry = table.get(parent)
                if entry:
                    cat, sig, summary, example = entry
                    stub, sig_line = _format_stub(
                        lang, clean_qual, cat, f"{clean_qual}  // 属于 {parent}: {sig}", summary, example
                    )
                    return _pack_match(lang, clean_qual, cat, sig, summary, stub, sig_line)
    if not entry:
        return None
    cat, sig, summary, example = entry
    stub, sig_line = _format_stub(lang, lookup_key, cat, sig, summary, example)
    return _pack_match(lang, lookup_key, cat, sig, summary, stub, sig_line)
