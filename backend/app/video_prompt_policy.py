"""Instructions supplied to the storyboard text model before it generates a prompt."""

CHARACTER_DIRECTION_RULE = (
    "人物镜保持主角面部身份与叙事重点，发型、发饰必须优先按用户要求、剧情年代和角色身份重新设计，同一连续场景保持一致；古代场景采用符合该时代的束发、发髻或相应发式，参考照片中的现代短发、刘海、烫染与造型不构成身份约束；"
    "允许合理的路人、观众或陪衬人物，不替换指定主角。除非用户明确要求，不得默认写入“发型不变”“无其他人物”“仅此一人出镜”等限制；"
    "人数标签仅描述主角人数，不限制背景人物。空镜仍不得出现人物。"
)
EXPRESSION_REQUIREMENT = "人物表情自然不僵硬"
LIVE_ACTION_REQUIREMENT = "视频整体画质类似实拍视频"
