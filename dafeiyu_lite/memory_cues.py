"""聊天记忆的本地线索。FTS 负责找候选，弱口头禅不能单独触发跨会话回忆。"""
from __future__ import annotations

import re

_FILLER = set("""
今天 昨天 明天 现在 刚才 刚刚 之前 上次 以前 上回 上个 这次 那次 那天 最近 一次 时候 当时
记得 还记 记住 得我 你记 记不 忘了 那个 那件 事情 这个 这件 那些 这些 什么 哪个 哪里 哪次 怎么
样了 谁啊 后来 了吗 说过 说的 说了 我说 聊天 群里 私聊 群聊 主人 肥鱼 大肥 一下 一起 一点
还是 我想 想起 想要 可以 觉得 有没有 没有 要不 能不 不能 是不 不是 是我 我们 你的 我的 喜欢
一直 真的 一个 好了 哈哈 谢谢 帮我 有点 知道 我在 好吗 在吗 的话 已经 在干
你怎 么了 你还 我还 你说 你知 你要 你是 还知 的名 我家 的那 前我 的事 过什 过的 些什
我要 想买 要去 我去 我也 还想 我喜 我最 最喜 是那 欢的 么样
有个 以为 过了 到了 说得 再帮 可不 刚好 你好 了吧 继续 那时
天怎 还好 了什 才说 刚说 我吗 谢你 你最 近怎 你刚 你今 得之 前的 事么 个吧 么呀
接着 着聊 聊刚 才群 里那
""".split())
_SENSITIVE = re.compile(
    r"验证码|密码|密钥|私钥|口令|令牌|身份证|银行卡|手机号|门牌|住址|家庭地址|详细地址|定位坐标|"
    r"别记|不要记|不许记|不用记|不能记|不想让你记|忘掉|忘了这件事|别告诉|保密|不要外传|只告诉你|别外传|别在群里|"
    r"(?:别|不用|不要|不许|不能)(?:再|帮我|把.{0,16})?(?:记下|记住|记录|保存|存进|告诉|分享|转发)|"
    r"我家在|我住在|收货地址|单元.{0,6}室|(?:经度|纬度)\s*[:：]?\s*\d|"
    r"(?:街道|小区|公寓|弄|巷|路)\s*[0-9一二三四五六七八九十]+号|\d{7,}|[\w.+-]+@[\w.-]+\.|https?://|(?:api[_ -]?key|token|password|secret|openid)\b",
    re.I,
)
_RECALL = re.compile(r"记得|上回|上次|那次|之前|那天|后来|还记|当时|说过|以前|老样子|又去|再去")
_CONTINUE = re.compile(r"接着|接上|刚才|刚刚|继续|后来呢|刚聊|刚说|说到哪|上回说|上次说|聊到哪")
_REMEMBER = re.compile(
    r"(?:^|[，,。！!；;]\s*)(?:顺便|还有)?(?:请|麻烦)?(?:你)?(?:帮我|给我|替我)?"
    r"(?:记住|记一下|记下来|记好)[，,：:\s]*(.{3,180})$"
)
# 只做小范围的同义补充。个性化的关联由记忆自带触发词和向量负责。
_SCENES = (
    ("下雨", "雨天", "雨伞", "淋雨", "大雨", "小雨", "暴雨"),
    ("猫咪", "家猫", "的猫", "橘猫", "小猫", "猫粮", "猫猫", "猫叫"),
    ("小狗", "狗狗", "狗粮", "遛狗", "家狗", "的狗"),
    ("骑行", "骑车", "自行车", "单车"),
    ("加班", "加班餐"),
    ("耳机", "耳罩", "耳塞"),
    ("奶茶", "茶饮", "珍珠奶茶"),
    ("咖啡", "拿铁", "美式咖啡", "冰美式"),
    ("点餐", "点菜", "下馆子", "聚餐"),
    ("夜班", "值夜", "通宵值班"),
    ("通勤", "上班路上", "下班路上"),
    ("出差", "商务旅行"),
)


def safe_detail(text: str) -> bool:
    return bool(text.strip()) and not _SENSITIVE.search(text)


def scene_terms(text: str) -> str:
    """从最后提到的话题开始，保留原词和常见的同场景表达。"""
    matches = [(max(text.rfind(w) for w in words), words) for words in _SCENES]
    return " ".join(word for pos, words in sorted(matches, reverse=True) if pos >= 0 for word in words)


def meaningful_terms(terms: list[str]) -> set[str]:
    return {t for t in terms if len(t) >= 2 and t not in _FILLER and not t.isdigit()}


def strong_match(query: str, terms: set[str], tokens: set[str]) -> bool:
    overlap = terms & tokens
    if not overlap:
        return False
    return (len(overlap) >= 2 or any(len(t) >= 3 for t in overlap)
            or bool(_RECALL.search(query)) or len(query) <= 6
            or any(t in words for words in _SCENES for t in overlap))


def continuing_topic(text: str) -> bool:
    return bool(_CONTINUE.search(text))


def explicit_memory(text: str) -> dict | None:
    """模型漏掉明确的记住请求时才兜底，不把试探性问句或敏感信息升级为事实。"""
    match = _REMEMBER.search(text.strip())
    if not match or not safe_detail(text) or re.search(r"[?？]|吗[。！!]*$|(?:记住|记一下)(?:了没|了吗|没有)", text):
        return None
    if re.search(r"比如|假如|如果|例子|举例|转述|翻译|台词|说[过了]?[,，：:]|[「」“”\x22]", text):
        return None
    body = match[1].strip()
    if len(body) < 3 or re.fullmatch(r"(?:刚才|这个|那个|这件|那件|上次|之前)(?:的|说的)?(?:事|话|事情)?[。！!]*", body):
        return None
    return {"action": "add", "target_id": None, "content": body, "tier": "opus", "importance": 6}


def clean_tags(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    parts = [p.strip() for p in re.split(r"[,，;；、\n]", raw) if 2 <= len(p.strip()) <= 20 and safe_detail(p)]
    return ",".join(dict.fromkeys(parts[:5]))


def memory_document(content: str, tags: str) -> str:
    """写入时与后台索引使用相同文本，带触发词的记忆也只向量化一次。"""
    tags = tags.strip()
    return f"{content} | 触发词：{tags}" if tags else content


def has_new_detail(old: str, new: str) -> bool:
    """避免把新增的时间、数量、口味等细节当成重复记忆吞掉。"""
    if old in new and len(new) - len(old) >= 3:
        return True
    markers = (r"(?:\d+(?:\.\d+)?|[零一二三四五六七八九十两半]+)"
               r"(?:分糖|点半|分钟|小时|毫升|公斤|千克|毫克|[小大]勺|点|次|天|杯|月|日|份|勺|克|元|岁|ml|kg|g)|"
               r"\d+(?:\.\d+)?|(?:星期|礼拜|周)[一二三四五六日天末]|上午|下午|晚上|凌晨|"
               r"不再|不要|不能|改成|换成|过敏|无糖|少糖|半糖|全糖|去冰|少冰|热的|冷的")
    # 保留顺序和次数，例如「周三早上、周五晚上」与「周五早上、周三晚上」。
    return re.findall(markers, old.casefold()) != re.findall(markers, new.casefold())
