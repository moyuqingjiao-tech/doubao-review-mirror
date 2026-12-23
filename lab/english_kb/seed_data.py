"""种子知识库：约 300 个已确认单词 + 15 项基础语法。

说明：
- 这是“第一步：知识底座”的测试数据，按一个刚学完基础时态的孩子的水平准备。
- 词汇按词性分组，方便边界检查器做词形还原和语法探测。
- 语法点 id 与 kb.py 里的探测规则共用一套命名。
"""

# 按词性分组；同一单词只出现在一个分组里（kb 初始化时会去重并校验）。
WORDS_BY_POS = {
    "pronoun": [
        "i", "you", "he", "she", "it", "we", "they",
        "me", "him", "her", "us", "them",
        "my", "your", "his", "its", "our", "their",
        "this", "that", "these", "those",
    ],
    "determiner": [
        "a", "an", "the", "some", "many", "all", "no", "not", "yes",
    ],
    "be": ["am", "is", "are", "be", "do", "does", "can", "have", "has"],
    "question_word": ["what", "where", "who", "when", "why", "how", "which"],
    "number": [
        "one", "two", "three", "four", "five", "six", "seven", "eight",
        "nine", "ten", "eleven", "twelve", "twenty", "thirty", "hundred",
    ],
    "color": [
        "red", "blue", "yellow", "green", "black", "white", "pink",
        "orange", "brown", "purple",
    ],
    "noun": [
        # family & people
        "family", "father", "mother", "dad", "mom", "brother", "sister",
        "son", "daughter", "baby", "boy", "girl", "man", "men", "woman",
        "women", "child", "children", "friend", "teacher", "student",
        "people", "king", "story", "country", "promise",
        # animals
        "cat", "dog", "bird", "fish", "horse", "sheep", "tiger",
        "monkey", "panda", "rabbit", "elephant", "bear",
        # body
        "head", "hair", "eye", "ear", "nose", "mouth", "face", "hand",
        "arm", "leg", "foot", "heart",
        # food
        "rice", "bread", "egg", "milk", "water", "juice", "apple",
        "banana", "cake", "meat", "tea", "fruit",
        # school
        "school", "class", "classroom", "book", "pen", "pencil", "bag",
        "desk", "chair", "paper", "homework", "lesson", "english",
        "chinese", "music", "computer",
        # time
        "day", "week", "month", "year", "today", "tomorrow", "yesterday",
        "morning", "afternoon", "evening", "night", "now", "time", "hour",
        "minute", "monday", "friday", "spring", "summer", "autumn",
        "winter", "birthday",
        # weather & nature & places
        "sun", "moon", "star", "sky", "cloud", "rain", "wind", "snow",
        "tree", "flower", "grass", "mountain", "river", "sea", "garden",
        "park", "home", "house", "room", "door", "window", "street",
        "city", "zoo", "peach",
    ],
    "verb": [
        "go", "come", "run", "jump", "walk", "swim", "sing", "dance",
        "read", "write", "draw", "play", "eat", "drink", "sleep", "get",
        "sit", "stand", "look", "see", "watch", "listen", "hear", "speak",
        "talk", "say", "tell", "ask", "answer", "give", "take", "make",
        "help", "love", "like", "want", "need", "know", "think", "feel",
        "work", "study", "learn", "teach", "live", "open", "close", "put",
        "find", "ride", "fly", "fight", "meet", "wait", "laugh", "cry",
        "smile", "hold", "bring", "win", "begin", "become", "buy", "cook",
        "clean",
    ],
    "adjective": [
        "big", "small", "long", "short", "tall", "old", "new", "young",
        "good", "bad", "happy", "sad", "hot", "cold", "warm", "cool",
        "fast", "strong", "kind", "brave", "hungry", "tired", "easy",
        "nice", "fine",
    ],
    "function": [
        "in", "on", "under", "near", "at", "with", "to", "from", "for",
        "of", "by", "and", "but", "very", "here", "there", "thank",
    ],
}

# 15 项基础语法：id / 中文名 / 给家长口述用的同义说法。
GRAMMAR_POINTS = [
    {"id": "present_simple", "name": "一般现在时",
     "aliases": ["一般现在时", "present_simple", "present simple", "一般现在"]},
    {"id": "present_continuous", "name": "现在进行时",
     "aliases": ["现在进行时", "present_continuous", "present continuous", "现在进行"]},
    {"id": "be_verb", "name": "be 动词（am/is/are）",
     "aliases": ["be动词", "be 动词", "am is are", "be_verb"]},
    {"id": "plural_nouns", "name": "名词复数",
     "aliases": ["名词复数", "复数", "plural_nouns", "plurals"]},
    {"id": "articles", "name": "冠词 a/an/the",
     "aliases": ["冠词", "articles", "a an the"]},
    {"id": "personal_pronouns", "name": "人称代词与物主代词",
     "aliases": ["人称代词", "物主代词", "代词", "personal_pronouns"]},
    {"id": "adjectives", "name": "形容词",
     "aliases": ["形容词", "adjectives"]},
    {"id": "prepositions_basic", "name": "常用介词 in/on/under/near 等",
     "aliases": ["介词", "prepositions_basic", "prepositions"]},
    {"id": "there_be", "name": "There be 句型",
     "aliases": ["there be", "there_be", "there be句型", "there is", "there are"]},
    {"id": "can_modal", "name": "情态动词 can",
     "aliases": ["情态动词can", "情态动词 can", "can的用法", "can_modal", "can"]},
    {"id": "yes_no_questions", "name": "一般疑问句",
     "aliases": ["一般疑问句", "yes_no_questions"]},
    {"id": "wh_questions", "name": "特殊疑问句",
     "aliases": ["特殊疑问句", "wh_questions"]},
    {"id": "negation", "name": "否定句 don't/doesn't/isn't 等",
     "aliases": ["否定句", "否定", "negation"]},
    {"id": "imperative", "name": "祈使句",
     "aliases": ["祈使句", "imperative"]},
    {"id": "conjunctions_basic", "name": "简单连词 and/but/or",
     "aliases": ["连词", "conjunctions_basic", "conjunctions"]},
]

# 扩展语法点：不在种子已确认档案里，但家长口述时可被识别并走审核；
# 每个 id 与 kb.py 的 _detect_grammar 探测特征同名，确认后对应超纲标记自动消失。
EXTENDED_GRAMMAR = [
    {"id": "past_simple", "name": "一般过去时",
     "aliases": ["一般过去时", "一般过去式", "过去式", "过去时", "past_simple", "past tense", "simple past"]},
    {"id": "perfect_tense", "name": "现在完成时",
     "aliases": ["现在完成时", "完成时", "present perfect", "present_perfect", "perfect tense"]},
    {"id": "future", "name": "一般将来时",
     "aliases": ["一般将来时", "将来时", "一般将来", "future tense", "simple future"]},
    {"id": "passive", "name": "被动语态",
     "aliases": ["被动语态", "被动", "passive voice"]},
    {"id": "comparative", "name": "比较级与最高级",
     "aliases": ["比较级", "最高级", "comparative", "superlative"]},
    {"id": "extra_modal", "name": "情态动词 must/should/may 等",
     "aliases": ["must", "should", "may", "might", "情态动词must", "情态动词should", "情态动词may"]},
]