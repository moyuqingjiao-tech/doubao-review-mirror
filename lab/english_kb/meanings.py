# -*- coding: utf-8 -*-
"""种子 304 词的中文释义表（供单词训练取义使用，不改变知识库状态）。

每个词给出一个最主要的、适合小学生的中文义；多义词用“；”分隔。
若知识库中已确认词条自带 meaning，则以知识库里的为准。
"""

MEANINGS = {
    # pronoun 22
    "i": "我", "you": "你；你们", "he": "他", "she": "她", "it": "它",
    "we": "我们", "they": "他们", "me": "我（宾格）", "him": "他（宾格）",
    "her": "她（宾格）；她的", "us": "我们（宾格）", "them": "他们（宾格）",
    "my": "我的", "your": "你的；你们的", "his": "他的", "its": "它的",
    "our": "我们的", "their": "他们的", "this": "这个", "that": "那个",
    "these": "这些", "those": "那些",
    # determiner 9
    "a": "一个", "an": "一个（元音前）", "the": "这；那（特指）",
    "some": "一些", "many": "许多", "all": "全部；所有", "no": "没有；不",
    "not": "不；没有", "yes": "是的",
    # be 9
    "am": "是（我）", "is": "是（他/她/它）", "are": "是（你/我们/他们）",
    "be": "是；成为", "do": "做；助动词", "does": "做（第三人称单数）",
    "can": "能；会", "have": "有；吃", "has": "有（第三人称单数）",
    # question_word 7
    "what": "什么", "where": "哪里", "who": "谁", "when": "什么时候",
    "why": "为什么", "how": "怎样；多么", "which": "哪一个",
    # number 15
    "one": "一", "two": "二", "three": "三", "four": "四", "five": "五",
    "six": "六", "seven": "七", "eight": "八", "nine": "九", "ten": "十",
    "eleven": "十一", "twelve": "十二", "twenty": "二十", "thirty": "三十",
    "hundred": "百；一百",
    # color 10
    "red": "红色；红色的", "blue": "蓝色；蓝色的", "yellow": "黄色；黄色的",
    "green": "绿色；绿色的", "black": "黑色；黑色的", "white": "白色；白色的",
    "pink": "粉色；粉色的", "orange": "橙色；橙子", "brown": "棕色；棕色的",
    "purple": "紫色；紫色的",
    # noun 125
    "family": "家庭；家人", "father": "父亲；爸爸", "mother": "母亲；妈妈",
    "dad": "爸爸", "mom": "妈妈", "brother": "兄弟；哥哥；弟弟",
    "sister": "姐妹；姐姐；妹妹", "son": "儿子", "daughter": "女儿",
    "baby": "婴儿；宝宝", "boy": "男孩", "girl": "女孩", "man": "男人；男子",
    "men": "男人们（man 的复数）", "woman": "女人；女子",
    "women": "女人们（woman 的复数）", "child": "孩子", "children": "孩子们",
    "friend": "朋友", "teacher": "老师", "student": "学生", "people": "人们",
    "king": "国王", "story": "故事", "country": "国家；乡村", "promise": "承诺；答应",
    "cat": "猫", "dog": "狗", "bird": "鸟", "fish": "鱼；钓鱼", "horse": "马",
    "sheep": "绵羊", "tiger": "老虎", "monkey": "猴子", "panda": "熊猫",
    "rabbit": "兔子", "elephant": "大象", "bear": "熊", "head": "头",
    "hair": "头发", "eye": "眼睛", "ear": "耳朵", "nose": "鼻子", "mouth": "嘴",
    "face": "脸", "hand": "手", "arm": "手臂", "leg": "腿", "foot": "脚",
    "heart": "心；心脏", "rice": "米饭；大米", "bread": "面包", "egg": "鸡蛋",
    "milk": "牛奶", "water": "水", "juice": "果汁", "apple": "苹果",
    "banana": "香蕉", "cake": "蛋糕", "meat": "肉", "tea": "茶",
    "fruit": "水果", "school": "学校", "class": "班级；课", "classroom": "教室",
    "book": "书", "pen": "钢笔；笔", "pencil": "铅笔", "bag": "包；书包",
    "desk": "书桌；课桌", "chair": "椅子", "paper": "纸", "homework": "家庭作业",
    "lesson": "课；一节课", "english": "英语；英国的", "chinese": "语文；中国的；中文",
    "music": "音乐", "computer": "电脑；计算机", "day": "天；白天", "week": "星期；周",
    "month": "月；月份", "year": "年；岁", "today": "今天", "tomorrow": "明天",
    "yesterday": "昨天", "morning": "早晨；上午", "afternoon": "下午",
    "evening": "傍晚；晚上", "night": "夜晚", "now": "现在", "time": "时间；时候",
    "hour": "小时", "minute": "分钟", "monday": "星期一", "friday": "星期五",
    "spring": "春天", "summer": "夏天", "autumn": "秋天", "winter": "冬天",
    "birthday": "生日", "sun": "太阳", "moon": "月亮", "star": "星星",
    "sky": "天空", "cloud": "云", "rain": "雨；下雨", "wind": "风", "snow": "雪；下雪",
    "tree": "树", "flower": "花", "grass": "草；草地", "mountain": "山",
    "river": "河；河流", "sea": "海；大海", "garden": "花园", "park": "公园",
    "home": "家", "house": "房子", "room": "房间", "door": "门", "window": "窗户",
    "street": "街道", "city": "城市", "zoo": "动物园", "peach": "桃子；桃树",
    # verb 65
    "go": "去；走", "come": "来", "run": "跑", "jump": "跳", "walk": "走；散步",
    "swim": "游泳", "sing": "唱歌", "dance": "跳舞", "read": "读；阅读",
    "write": "写", "draw": "画", "play": "玩；打（球）；演奏", "eat": "吃",
    "drink": "喝；饮料", "sleep": "睡觉", "get": "得到；到达；变得",
    "sit": "坐", "stand": "站；站立", "look": "看；看起来", "see": "看见",
    "watch": "观看；手表", "listen": "听", "hear": "听见", "speak": "说；讲",
    "talk": "交谈；说话", "say": "说", "tell": "告诉；讲述", "ask": "问；要求",
    "answer": "回答；答案", "give": "给", "take": "拿；带走；花费", "make": "做；制作",
    "help": "帮助", "love": "爱；喜爱", "like": "喜欢；像", "want": "想要",
    "need": "需要", "know": "知道；认识", "think": "想；认为", "feel": "感觉；觉得",
    "work": "工作；起作用", "study": "学习；研究", "learn": "学习；学会",
    "teach": "教", "live": "居住；生活", "open": "打开", "close": "关上；关闭",
    "put": "放", "find": "找到；发现", "ride": "骑；乘坐", "fly": "飞；放飞",
    "fight": "打架；战斗", "meet": "遇见；见面", "wait": "等待", "laugh": "笑",
    "cry": "哭；叫喊", "smile": "微笑", "hold": "握住；拿着", "bring": "带来",
    "win": "赢；获胜", "begin": "开始", "become": "变成；成为", "buy": "买",
    "cook": "做饭；烹饪", "clean": "打扫；干净的",
    # adjective 25
    "big": "大的", "small": "小的", "long": "长的", "short": "短的；矮的",
    "tall": "高的", "old": "老的；旧的", "new": "新的", "young": "年轻的",
    "good": "好的", "bad": "坏的；差的", "happy": "快乐的；高兴的",
    "sad": "悲伤的；难过的", "hot": "热的", "cold": "冷的", "warm": "温暖的",
    "cool": "凉爽的；酷的", "fast": "快的", "strong": "强壮的", "kind": "善良的；种类",
    "brave": "勇敢的", "hungry": "饥饿的", "tired": "疲倦的", "easy": "容易的",
    "nice": "好的；友好的", "fine": "好的；晴朗的",
    # function 17
    "in": "在……里面", "on": "在……上面", "under": "在……下面", "near": "在……附近",
    "at": "在（某处/某时）", "with": "和……一起；用", "to": "到；向；去",
    "from": "从；来自", "for": "为了；给", "of": "……的", "by": "乘；在……旁边",
    "and": "和；并且", "but": "但是", "very": "非常", "here": "这里",
    "there": "那里；有", "thank": "感谢",
}


def get_meaning(word: str) -> str:
    """取词的中文释义，找不到返回空串。"""
    return MEANINGS.get((word or "").strip().lower(), "")