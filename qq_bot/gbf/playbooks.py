# ruff: noqa: E501, RUF001   # 攻略条目是中文长句/希腊字母，按语义断行反而难读
"""GBF 副本攻略库：按「副本 + 打法」组织的配队模板。

数据来自中文 wiki 的 Boss 页与攻略页；极巴没有现成 wiki 配队，只记录机制与
打法要求。这里只放角色与主角职业，不含武器盘/召唤石。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Member:
    """攻略模板里的一个角色；cid 用于对齐数据库里的最新名字。"""

    cid: int | None
    name: str
    why: str = ""


@dataclass(frozen=True)
class Variant:
    """同一打法下的具体编成（神石/方阵、1T/3T、不同角色轴）。"""

    name: str
    job: str
    members: tuple[Member, ...]
    backline: tuple[Member, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class Play:
    """一种打法。tags 用来匹配用户说的 FA / 速刷 / 手操 / 跑T / solo。"""

    name: str
    tags: tuple[str, ...]
    summary: str
    job: str
    job_note: str = ""
    members: tuple[Member, ...] = ()
    backline: tuple[Member, ...] = ()
    variants: tuple[Variant, ...] = ()
    substitutes: tuple[tuple[int, tuple[Member, ...]], ...] = ()
    substitute_notes: tuple[tuple[int, str], ...] = ()
    rotation: tuple[str, ...] = ()
    checks: tuple[str, ...] = ()
    tips: tuple[str, ...] = ()


@dataclass(frozen=True)
class Raid:
    key: str
    aliases: tuple[str, ...]
    title: str
    element: str
    counter: str | None
    rank: str
    party_size: int
    difficulty: str
    mechanics: tuple[str, ...]
    plays: tuple[Play, ...]
    level: str = ""
    hp: str = ""
    notes: tuple[str, ...] = ()


WILNAS = Member(3040381000, "威尔纳斯", "超高 DPT、暖火伤；通常轴主力")
PERCIVAL = Member(3040425000, "帕西瓦尔", "9 倍全体技伤 + 燦炎；没有下位替代")
MICHAEL = Member(3040440000, "米迦勒", "奥义值上升量，辅助全队 DPT")
SATE = Member(3040280000, "萨缇洛斯", "5 号位援护/复活，给主力创造输出窗口")
REINHARD = Member(3040274000, "莱茵哈撒", "5 号位回避/反击，换上场吃伤害")
EZEL = Member(3040039000, "艾瑟尔", "高 DPT，可替代威尔纳斯")
ANILA = Member(3040027000, "阿妮拉", "火属性奥义值上升量，可替代米迦勒")
MEDUSA = Member(3040389000, "美杜莎", "用 3 技能锁预兆，替代威尔纳斯")
SILVA_FIRE = Member(3040391000, "席尔瓦（火）", "奥义轴核心")
ISHMIR = Member(3040343000, "伊休米尔", "高奥义性能")
ZETA = Member(3040499000, "泽塔", "1T 蓝箱核心，奥义/追击爆发")
TICO = Member(None, "缇可（火）", "2026-12 新角色；库内暂无火属性画像")
FRAUX = Member(3040161000, "芙劳", "后排辅助，提供刻印/回复类支援")
RAGAZZO = Member(3040481000, "拉加佐", "2-3T 轴输出，可换泽塔打更长线")
MICABOSHI = Member(3040658000, "米卡波西", "solo 轴核心，消耗 HP 换输出")
SANCHIRA = Member(3040633000, "桑琪拉", "方阵剑豪轴，治疗/驱散/无敌")
SABIRBARA = Member(3040490000, "萨比尔巴拉", "方阵剑豪轴，奥义/追击")
ATUM = Member(3040601000, "阿图姆", "方阵剑豪轴，弱体/输出")
AGLOVAL = Member(3040545000, "阿古罗瓦尔", "方阵起源战士轴，驱散/弱体免疫")
HECATE = Member(3040450000, "赫卡忒", "3T 残业轴，刻印核心")
WAMDUS = Member(3040562000, "瓦姆杜斯", "圣诞火属性；1T/爆发核心")
ALANAAN = Member(3040167000, "阿拉南", "后排/领域支援；蓝箱轴常见")

# 无限HL（水属性队）
VAJRA_WATER = Member(3040147000, "瓦姬拉（水）", "奥义轴核心，水属性奥义循环/月相")
WAMDUS_WATER = Member(3040419000, "瓦姆杜斯（水）", "奥义轴核心；可用安/乌诺替代")
HAZEL_WATER = Member(3040168000, "哈泽丽拉（水）", "奥义/回复，被动4给全队满月")
AN_WATER = Member(3040132000, "安（水）", "防御向替代，减伤/回复")
UNO = Member(3040030000, "乌诺", "防御向替代，减伤/格挡")
POSEIDON = Member(3040348000, "波塞冬", "通常轴爆发，普攻占比高")
LILY_WATER = Member(3040007000, "莉莉（水）", "火属性伤害减免/回复，通常轴核心")
LANCELOT_WATER = Member(3040023000, "兰斯洛特（水）", "通常轴输出")
KATOL = Member(3040033000, "卡托尔", "通常轴替代，延长火属性伤害减免")
LUCIO_WATER = Member(3040286000, "路西欧（水）", "星遗猎手轴输出")
ERIKA = Member(3040421000, "艾丽卡", "星遗猎手轴辅助")
GWYN_WATER = Member(3040406000, "格温（水）", "狩猎玩法爆发输出")

# 齐格飞HL（风属性队）
LICH_WIND = Member(3040427000, "巫妖（风）", "技伤轴核心")
ENYO_WIND = Member(3040365000, "厄倪俄（风）", "技伤轴输出")
NIO = Member(3040038000, "妮欧（风）", "弱体/九界繁荣；高难核心")
ESTARRIOLA = Member(3040163000, "埃斯塔利奥拉（风）", "高频驱散/弱体")
U_FRIDAY = Member(3040442000, "U·星期五小姐（风）", "周五替代妮欧/埃斯塔利奥拉")
SERUEL = Member(3040175000, "瑟蕾菲拉（风）", "妮欧的下位替代")
EWIYAR_WIND = Member(3040452000, "伊维亚（风）", "通常轴辅助")
KORWA_WIND = Member(3040127000, "可露瓦（风）", "通常轴辅助")
NARMAYA_WIND = Member(3040335000, "娜尔梅亚（风）", "通常轴输出")

# 科斯莫斯HL（暗属性队）
ZERO = Member(3040265000, "零（暗）", "通常轴核心；白眼视让HP预兆伤害归0")
NIA = Member(3040169000, "尼娅（暗）", "通常轴核心；领域/永久誓言")
HALLUEL_DARK = Member(3040443000, "哈鲁特&马鲁特（暗）", "攻击大幅UP，通常轴输出")
FEDIEL = Member(3040376000, "菲迪埃尔（暗）", "奥义轴核心；领域/屏障")
SHIS_DARK = Member(3040035000, "希斯（暗）", "奥义轴输出")
LICH_DARK = Member(3040357000, "巫妖（暗）", "奥义轴输出/辅助")
ILZA_DARK = Member(3040456000, "伊尔莎（暗）", "剑豪轴平衡调停之力")

# 阿加斯提亚HL（光属性队）
NOA = Member(3040255000, "诺亚（光）", "调谐减速轴核心")
YUNI = Member(3040390000, "尤妮（光）", "援护/CT清空；调谐与剑豪轴都用")
VIRA_LIGHT = Member(3040141000, "维拉（光）", "援护/净化，处理60次预兆")
FIF = Member(3040034000, "芬芙（光）", "剑豪轴核心；限界超越奥义减速")
NEHAN = Member(3040341000, "涅槃（光）", "剑豪轴替代；狼汤永续奥义")
AGLOVAL_LIGHT = Member(3040322000, "阿古罗瓦尔（光）", "技伤输出")
MAKIRA_LIGHT = Member(3040372000, "玛琪拉（光）", "技伤输出")
KUBIRA = Member(3040197000, "库碧拉（光）", "技伤输出")
SHIVA_LIGHT = Member(3040352000, "湿婆（光）", "奥义输出")
LU_WOH_LIGHT = Member(3040449000, "露·欧（光）", "奥义输出")
COSMOS = Member(3040467000, "科斯莫斯（光）", "奥义输出/后40%解预兆")
MUGEN_LIGHT = Member(3040428000, "无限（光）", "平A输出")
MAKURA_LIGHT = Member(3040441000, "玛蔻拉（光）", "平A输出")

# 迪亚斯珀拉HL（土属性队）
OKTO = Member(3040037000, "奥克托", "自发奥义轴核心")
SATYROS_EARTH = Member(3040375000, "萨缇洛斯（土）", "自发奥义轴，复活/援护")
KUKURU_EARTH = Member(3040361000, "库库鲁（土）", "救援通常轴最优先，弱体/输出")
SINDALA_EARTH = Member(3040377000, "辛妲拉（土）", "库库鲁的替代；完全回避/全体援护")
LOBELIA_EARTH = Member(3040165000, "洛贝利亚（土）", "技伤轴核心；后排被动3塔")
MAKIRA_EARTH = Member(3040107000, "玛琪拉（土）", "通常轴/技伤轴辅助")
SORIZ = Member(3040170000, "索利茲（土）", "技伤轴输出")
CAIM = Member(3040164000, "凯姆（土）", "最速4T核心；把全队受伤转水")
ILNOT_EARTH = Member(3040345000, "伊尔诺特（土）", "最速4T辅助")
VIKALA_EARTH = Member(3040408000, "碧卡拉（土）", "再攻击收尾")
SARASA = Member(3040032000, "萨拉萨（土）", "原爆点爆发")
ALOUETTE_EARTH = Member(3040019000, "阿露露梅娅（土）", "护盾/耐久")
ZETA_BASARA = Member(3040239000, "泽塔&巴萨拉卡（土）", "FA/刷新A玩法核心")

LEVI_MEMBERS = {
    "shatora": Member(3040313000, "夏托拉", "治疗/弱体，净化与破防"),
    "gold": Member(3040297000, "金骑士", "治疗/弱体，驱散与回复"),
    "okto": Member(3040037000, "奥克托", "暴击，奥义队常见核心"),
    "silva_earth": Member(3040291000, "席尔瓦（土）", "输出，追击/奥义连锁"),
    "charlotte": Member(3040010000, "夏洛特", "后排被动：全队初始奥义值 +5%，0 键启动用"),
    "siegfried": Member(3040025000, "齐格飞", "输出/追击"),
    "uriel": Member(3040501000, "乌列尔", "弱体，驱散"),
    "lobelia": Member(3040165000, "洛贝利亚", "治疗/输出，追击与回复"),
    "olivier": Member(3040508000, "奥莉薇尔", "弱体/输出，追击与弱体赋予"),
    "emilia": Member(3040444000, "艾米莉亚", "即死回避与回避"),
    "alouette": Member(3040019000, "阿露露梅娅", "护盾"),
    "magisa": Member(3040247000, "玛姬莎", "弱体，驱散与追击"),
    "yggdrasil": Member(3040125000, "尤格多拉希尔", "护盾与暴击"),
    "blodia": Member(3040158000, "布洛蒂亚", "弱体，驱散/弱体赋予/攻刃"),
    "shushuko": Member(3040527000, "秀秀珂", "护盾"),
    "caim": Member(3040164000, "凯姆", "治疗，回复/净化/驱散"),
}


SIETE = Raid(
    key="Boss/希耶提HL",
    aliases=("老七", "老7", "希耶提", "希耶提HL", "七天", "风七", "siete"),
    title="希耶提HL",
    element="风",
    counter="火",
    rank="200",
    party_size=6,
    difficulty="高难 / 速刷",
    mechanics=(
        "非火属性角色入场时会被强制战斗不能（复活不可）；BOSS 开场锁血 10% 并带 5 层剑光，必须是火属性队伍。",
        "加入战斗时发动徽记：我方全体被施加召唤石使用间隔重置，开局召唤石全部进 CD；1T 轴召不出太阳/麒麟等召唤，只能靠角色技能与奥义爆发。",
        "剑光最大 5 层：解除架势技/咏唱技掉 2 层，层数越高 BOSS 攻击/连击越强。",
        "FC 槽：BOSS 放架势/咏唱技 +25%；满槽获得列王残像，我方用技能会被无效并吃 3 万风伤 + 召唤 CD 重置。",
        "满豆预兆「无限造物 / 徽记」需要在预兆回合造成 7777.7777 万伤害；徽记后下一回合是百万兵刃（8 次 17,777 固定伤害，必中/无视 cut，BOSS 获得 1 回合无敌，预兆中常驻无敌）。",
        "9 回合结束触发七星的辉煌；10% 七星辉光对含后排全体造成 77,777 无属性伤害，被击杀不可复活。",
        "剑光满层与百万兵刃的无敌窗口会压缩输出，需要高 DPT 或稳定的预兆处理。",
    ),
    plays=(
        Play(
            name="1T 蓝箱 FA（最速到线）",
            tags=("速刷", "周回", "蓝箱", "1T蓝箱", "FA"),
            summary=(
                "2026-12 的最速 1T 到 400 万蓝箱线；神石起源枪兵为主，"
                "部分编成到线后还能残业。"
            ),
            job="起源枪兵 / 起源巫师",
            job_note="神石盘；1T 到线后按队伍强度决定是否继续残业。",
            variants=(
                Variant(
                    name="神石 起源枪兵（ルミナス槍）",
                    job="起源枪兵",
                    members=(ZETA, PERCIVAL, WAMDUS),
                    backline=(FRAUX, MICHAEL),
                    note="1T 到线；10% 后喝奥ルポ继续。",
                ),
                Variant(
                    name="神石 起源枪兵（ランオリ）",
                    job="起源枪兵",
                    members=(EZEL, TICO, PERCIVAL),
                    backline=(ALANAAN, FRAUX),
                    note=(
                        "1T 到线；8~9 万 HP，10% 后仍可行动。"
                        "伤害够或要打 2T 以上时，关帕西瓦尔 1、阿拉南 3。"
                    ),
                ),
            ),
            rotation=(
                "开局刷新，按角色 ON 技能顺序爆发；老七开场徽记会重置召唤 CD，1T 召不出太阳，别把窗口浪费在等召唤上。",
                "攻击到 400 万贡献即到蓝箱线；后续按血线决定残业或退。",
            ),
            checks=(
                "蓝箱线 = 400 万贡献；1T 轴对武器盘和召唤要求很高。",
                "10% 七星辉光 77,777 无属性伤害（含后排）；1T 编成通常靠奥ルポ把 HP 拉到 8 万以上硬吃。",
            ),
            tips=(
                "1T 编成残业能力弱，房间里打得慢时不要硬留；3T/剑豪轴更适合残业。",
                "方阵玩家优先看下面的 3T 蓝箱轴。",
            ),
        ),
        Play(
            name="3T 蓝箱 + 残业",
            tags=("速刷", "周回", "蓝箱", "3T蓝箱", "残业", "FA"),
            summary=(
                "3T 左右到 400 万蓝箱线，之后还能继续处理 CT 预兆和 10%；"
                "比 1T 更适合野队残业。"
            ),
            job="剑豪 / 起源枪兵 / 魔导潜士",
            job_note="方阵和神石都有；剑豪/枪兵轴对角色要求相对低。",
            variants=(
                Variant(
                    name="方阵 剑豪 3T",
                    job="剑豪",
                    members=(SANCHIRA, SABIRBARA, ATUM),
                    backline=(FRAUX, MICHAEL),
                    note="3T 到线；HP 8 万以上可残业，还能顺手练 trace 技能。",
                ),
                Variant(
                    name="方阵 起源枪兵 3T",
                    job="起源枪兵",
                    members=(EZEL, ZETA, PERCIVAL),
                    backline=(ALANAAN, MICHAEL),
                    note="3T 到线；4T 后吃不住特动，房间快时用刷新殴。",
                ),
                Variant(
                    name="神石 魔导潜士 2~3T",
                    job="魔导潜士",
                    members=(EZEL, RAGAZZO, PERCIVAL),
                    backline=(FRAUX, MICHAEL),
                    note="2~3T；想更快可把艾瑟尔换瓦姆杜斯，想打长线可把拉加佐换泽塔。",
                ),
                Variant(
                    name="神石 起源枪兵 + 赫卡忒（无季节限定）",
                    job="起源枪兵",
                    members=(EZEL, PERCIVAL, HECATE),
                    backline=(MICHAEL, ALANAAN),
                    note=(
                        "3T 到线后继续残业；CT 预兆能稳定解 2~3 次。"
                        "赫卡忒负责刻印，没有季节限定角色。"
                    ),
                ),
            ),
            rotation=(
                "基本全自动；CT 预兆回合用主角 3、艾瑟尔 1/1 补伤害解除。",
                "10% 预兆用奥ルポ把 HP 回到 8 万以上后直接攻击；格挡无效，别浪费 guard。",
            ),
            checks=(
                "到线后不要立刻退：3T 轴的价值在残业，能继续处理 10% 和后续特动。",
                "1T 轴残业弱；野队如果打不完，优先用 3T/剑豪轴。",
            ),
            tips=(
                "方阵兽王 12T 也能稳定到线，但慢；适合不想凹 1T/3T 的玩家。",
                "赫卡忒轴的 10% 处理：奥ルポ回 HP 8 万以上，素受 77,777。",
            ),
        ),
        Play(
            name="solo FA（2026-12）",
            tags=("solo", "FA", "手操", "高难"),
            summary=(
                "神石 8~9 分钟、方阵 15~20 分钟的 solo FA；"
                "剑豪轴最稳，起源巫师/战士轴更快但硬件要求高。"
            ),
            job="起源巫师 / 起源战士 / 剑豪",
            job_note="奥义 ON/OFF 按编成；solo 更看 HP 线和 10% 处理。",
            variants=(
                Variant(
                    name="神石 起源巫师 8 分",
                    job="起源巫师",
                    members=(MICABOSHI, EZEL, RAGAZZO),
                    backline=(FRAUX, PERCIVAL),
                    note="奥义 OFF；破壊武器 5 凸可压到 6~7 分。",
                ),
                Variant(
                    name="神石 起源战士 9 分",
                    job="起源战士",
                    members=(EZEL, WAMDUS, RAGAZZO),
                    backline=(FRAUX, PERCIVAL),
                    note="奥义 OFF；瓦姆杜斯可换米卡波西，速度慢 30~40 秒。",
                ),
                Variant(
                    name="方阵 起源战士 15 分",
                    job="起源战士",
                    members=(MICABOSHI, ZETA, AGLOVAL),
                    backline=(FRAUX, PERCIVAL),
                    note="奥义 ON；主角和米卡波西启动前靠阿古罗瓦尔补耐久。",
                ),
                Variant(
                    name="方阵 剑豪 20 分",
                    job="剑豪",
                    members=(SANCHIRA, SABIRBARA, ATUM),
                    backline=(FRAUX, MICHAEL),
                    note="最稳；全员最大 HP 至少 9 万，硬吃 10% 特动。",
                ),
            ),
            rotation=(
                "solo 基本全自动，重点是把 HP 线拉到 8~9 万以上。",
                "10% 预兆用奥ルポ回满后素受；之后用剩余奥义/技能收尾。",
            ),
            checks=(
                "solo 的 10% 七星辉光同样打含后排 77,777；HP 不够会直接掉人。",
                "方阵剑豪轴最稳但 20 分；神石轴快，但盘子不够时容易翻。",
            ),
        ),
        Play(
            name="旧版通常轴（狂战士）",
            tags=("手操", "高难", "旧版"),
            summary=(
                "以普通攻击和再攻击为主的狂战士轴，DPT 高；"
                "用米迦勒/维京/战鬼的再攻击把输出窗口拉满。"
            ),
            job="狂战士",
            job_note=(
                "主手虚诈之挂链（终末之神器）；主角 1 技能 + 战鬼 3 技能 + "
                "米迦勒 2 技能 + 维京，可给全队再攻击。"
            ),
            members=(WILNAS, PERCIVAL, MICHAEL),
            backline=(SATE, REINHARD),
            substitutes=(
                (WILNAS.cid, (EZEL, MEDUSA)),
                (MICHAEL.cid, (ANILA,)),
            ),
            substitute_notes=(
                (PERCIVAL.cid, "帕西瓦尔暂时没有下位替代；缺他建议改奥义轴或技伤轴。"),
            ),
            rotation=(
                "起手暖机，先把威尔纳斯的火伤和米迦勒的奥义循环跑起来。",
                "3/4T 若带美杜莎，用她的 3 技能锁预兆；6T 用帕西瓦尔 3 技能解第 2 个预兆。",
                "其余回合把伤害堆到 7777 万解无限造物/徽记，10% 前留好 FC 与奥义。",
            ),
            checks=(
                "满豆预兆单回合 7777.7777 万伤害。",
                "10% 七星辉光 77,777 无属性伤害（含后排），需要 HP 线或即死回避。",
            ),
            tips=(
                "这套也能当 FA 骨架，但预兆处理要看盘子和角色练度，不能保证稳定取消。",
            ),
        ),
        Play(
            name="旧版奥义轴（剑豪）",
            tags=("手操", "高难", "旧版"),
            summary="剑豪 + 终末神器的奥义轴，靠奥义伤害和奥义连锁解预兆。",
            job="剑豪",
            job_note="主手 1040909300，搭配 1040420400；通常还要讴歌之挂链。",
            members=(SILVA_FIRE, WILNAS, MICHAEL),
            backline=(ISHMIR, SATE),
            substitutes=(
                (WILNAS.cid, (EZEL, MEDUSA)),
                (MICHAEL.cid, (ANILA,)),
            ),
            substitute_notes=(
                (SILVA_FIRE.cid, "没有同定位替代时，换其他高奥义性能角色。"),
                (PERCIVAL.cid, "帕西瓦尔没有下位替代。"),
            ),
            rotation=(
                "用剑豪和终末神器拉奥义性能，尽量每回合打满奥义链。",
                "满豆预兆同样要 7777 万 DPT；奥义轴的优势是爆发窗口更整齐。",
                "10% 前留好 FC，避免七星辉光击杀后排。",
            ),
            checks=(
                "满豆预兆单回合 7777.7777 万伤害。",
                "10% 七星辉光 77,777 无属性伤害（含后排）。",
            ),
            tips=("使用下位替代时 DPS 会下降，需要更高的武器盘/召唤硬件。",),
        ),
        Play(
            name="旧版技伤跑T（黑猫道士 / 愈神）",
            tags=("手操", "高难", "旧版", "跑T"),
            summary=(
                "用萨缇洛斯的自动技能/援护能力，配合黑猫道士或愈神无视特动跑回合；"
                "输出骨架仍是威尔纳斯/帕西瓦尔/米迦勒。"
            ),
            job="黑猫道士 / 愈神",
            job_note="黑猫道士偏技伤与奥义循环；愈神偏续航，适合长线跑T。",
            members=(WILNAS, PERCIVAL, MICHAEL),
            backline=(SATE, REINHARD),
            substitutes=(
                (WILNAS.cid, (EZEL, MEDUSA)),
                (MICHAEL.cid, (ANILA,)),
            ),
            substitute_notes=(
                (PERCIVAL.cid, "帕西瓦尔没有下位替代；缺他这套跑T强度会明显下降。"),
            ),
            rotation=(
                "靠低直前行动跑高回合数，用技伤和奥义循环压血。",
                "不强行解每一个预兆，但要保证 7777 万 DPT 的满豆能解。",
                "10% 前确认后排血线和 FC，避免七星辉光直接清场。",
            ),
            checks=(
                "满豆预兆单回合 7777.7777 万伤害。",
                "10% 七星辉光 77,777 无属性伤害（含后排）。",
            ),
        ),
    ),
    notes=(
        "2026-12 主流是「1T/3T 蓝箱 FA」和「solo FA」；旧版通常轴/奥义轴/技伤跑T 只作手操参考。",
        "蓝箱线 = 400 万贡献；1T 看硬件，3T 更适合野队残业。",
        "帕西瓦尔仍是核心；部分 2026 编成会用到火属性缇可，当前库里还没有她的画像。",
        "wiki 攻略写于 2023 年；最新编成来自 Kamigame（2026-12-02）与 ClockLeaf（2026-08-19）。",
    ),
)


LEVIATHAN = Raid(
    key="Boss/利维坦·沧溟玛格纳HL",
    aliases=("水3.0", "水三零", "沧溟", "利维坦沧溟", "利维坦·沧溟玛格纳HL", "泥鳅3.0"),
    title="利维坦·沧溟玛格纳HL",
    element="水",
    counter="土",
    rank="150",
    party_size=18,
    difficulty="方阵 3.0 / 周回",
    mechanics=(
        "沧溟·真理 10 层：1 回合内发动 3 次奥义或使用 6 次攻击技能减 1 层。",
        "每减 1 层，绿箱概率 +1 层并获得 20 万贡献；层数越高 BOSS 攻击/减伤越高，普攻有概率驱散我方 2 个强化。",
        "普攻赋予溺衰（最大 4 层）；溺衰按层数给防御 DOWN、每回合 2500 伤害、魅惑、回合结束绝命。",
        "土属性奥义连锁发生时，按连锁数减少溺衰层数。",
        "90%/60%/30% 溟镜：3 倍水伤 + 奥义上升量 DOWN；BOSS 获得 4 回合溟镜（弱耐 UP/反射 10 次）和 30% 高扬；用土属性奥义连锁「Diastrofism」解除。",
        "满豆 水·炮弹：全体水伤 + 1 层溺衰 + 水防 DOWN；吞噬·一切：10 次水乱击（无视 cut）+ 3 层溺衰 + 防御大幅 DOWN + 驱散全部强化；25%/10% 还会再放吞噬·一切。",
    ),
    plays=(
        Play(
            name="0 键速刷（摇滚新星）",
            tags=("速刷", "周回"),
            summary="1 回合 0 键到线；靠摇滚新星和奥义/技伤直接压血。",
            job="摇滚新星",
            job_note="攻略原编成；以 0 键 1T 到线为目标。",
            members=(
                LEVI_MEMBERS["shatora"],
                LEVI_MEMBERS["gold"],
                LEVI_MEMBERS["okto"],
            ),
            backline=(
                LEVI_MEMBERS["silva_earth"],
                LEVI_MEMBERS["charlotte"],
            ),
            rotation=(
                "开场直接交奥义/技伤，1T 内把血压到目标线。",
                "需要保证 3 奥义或 6 次攻击技能，第一时间减沧溟·真理层数。",
            ),
            checks=(
                "土属性奥义连锁清溺衰、解溟镜。",
                "0 键编成对武器盘和召唤要求高。",
            ),
            tips=("夏洛特放后排吃「全队初始奥义值 +5%」被动，不需要上场输出。",),
        ),
        Play(
            name="0 键速刷（阴阳师）",
            tags=("速刷", "周回"),
            summary="2 回合 0 键到线；阴阳师轴，齐格飞可换任意奥义后追击技能伤害角色。",
            job="阴阳师",
            job_note="攻略原编成；以 2T 0 键到线为目标。",
            members=(
                LEVI_MEMBERS["gold"],
                LEVI_MEMBERS["siegfried"],
                LEVI_MEMBERS["okto"],
            ),
            backline=(
                LEVI_MEMBERS["uriel"],
                LEVI_MEMBERS["lobelia"],
            ),
            substitute_notes=(
                (LEVI_MEMBERS["siegfried"].cid, "任意奥义后追击技能伤害的角色。"),
            ),
            rotation=(
                "开场交奥义，靠阴阳师和齐格飞的追击补伤害。",
                "第 2 回合收尾；注意溟镜的反射，避免多段小伤害被反死。",
            ),
            checks=("土属性奥义连锁清溺衰、解溟镜。",),
        ),
        Play(
            name="FA（武僧 · 奥莉薇尔轴）",
            tags=("FA", "周回"),
            summary="武僧 FA，奥莉薇尔/艾米莉亚/阿露露梅娅提供输出、回避与护盾。",
            job="武僧",
            job_note="攻略原编成；适合稳定 FA 跑层。",
            members=(
                LEVI_MEMBERS["olivier"],
                LEVI_MEMBERS["emilia"],
                LEVI_MEMBERS["alouette"],
            ),
            backline=(
                LEVI_MEMBERS["uriel"],
                LEVI_MEMBERS["caim"],
            ),
            rotation=(
                "让武僧自动技能和土属性奥义连锁持续运转。",
                "优先保证每回合 3 奥义或 6 次攻击技能，稳定减沧溟·真理。",
            ),
            checks=("土属性奥义连锁清溺衰、解溟镜。",),
        ),
        Play(
            name="FA（武僧 · 玛姬莎轴）",
            tags=("FA", "周回"),
            summary="武僧 FA，玛姬莎驱散/追击，尤格多拉希尔提供护盾与暴击。",
            job="武僧",
            job_note="攻略原编成；适合稳定 FA 跑层。",
            members=(
                LEVI_MEMBERS["magisa"],
                LEVI_MEMBERS["emilia"],
                LEVI_MEMBERS["yggdrasil"],
            ),
            backline=(
                LEVI_MEMBERS["lobelia"],
                LEVI_MEMBERS["caim"],
            ),
            rotation=(
                "玛姬莎负责驱散与追击，尤格多拉希尔补护盾/暴击。",
                "维持 3 奥义或 6 次攻击技能，别让沧溟·真理堆回去。",
            ),
            checks=("土属性奥义连锁清溺衰、解溟镜。",),
        ),
        Play(
            name="FA（兽王 · 奥莉薇尔轴）",
            tags=("FA", "周回"),
            summary="兽王 FA，奥莉薇尔/乌列尔/尤格多拉希尔兼顾输出、驱散与护盾。",
            job="兽王",
            job_note="攻略原编成；适合稳定 FA 跑层。",
            members=(
                LEVI_MEMBERS["olivier"],
                LEVI_MEMBERS["uriel"],
                LEVI_MEMBERS["yggdrasil"],
            ),
            backline=(
                LEVI_MEMBERS["lobelia"],
                LEVI_MEMBERS["caim"],
            ),
            rotation=(
                "兽王自动技能配合土属性奥义连锁。",
                "乌列尔驱散、尤格多拉希尔护盾，优先保血线。",
            ),
            checks=("土属性奥义连锁清溺衰、解溟镜。",),
        ),
        Play(
            name="FA（兽王 · 神盾轴）",
            tags=("FA", "周回"),
            summary="兽王 FA，阿露露梅娅/布洛蒂亚/秀秀珂堆护盾与弱体。",
            job="兽王",
            job_note="攻略原编成；适合稳定 FA 跑层。",
            members=(
                LEVI_MEMBERS["alouette"],
                LEVI_MEMBERS["blodia"],
                LEVI_MEMBERS["shushuko"],
            ),
            backline=(
                LEVI_MEMBERS["uriel"],
                LEVI_MEMBERS["caim"],
            ),
            rotation=(
                "先用布洛蒂亚驱散/弱体，再让兽王和护盾角色稳住血线。",
                "维持 3 奥义或 6 次攻击技能，稳定减层。",
            ),
            checks=("土属性奥义连锁清溺衰、解溟镜。",),
        ),
    ),
    notes=(
        "编成来自中文 wiki 的「创树方阵篇 / Leviathan Mare Omega」页面。",
        "0 键/FA 都依赖武器盘与召唤；这里只给角色与职业，不含盘子和召唤。",
    ),
)


UBAHA = Raid(
    key="Boss/究极巴哈姆特HL",
    aliases=("极巴", "究极巴", "究极巴哈", "究极巴哈姆特", "究极巴哈姆特HL", "ubaha"),
    title="究极巴哈姆特HL",
    element="无",
    counter=None,
    rank="130",
    party_size=6,
    difficulty="高难 / 手操",
    mechanics=(
        "无属性，6 人，HP 4.2 亿，防御 11；开场 10% 光暗抗性，随血量降低到 0。",
        "所有特殊行动无视麻痹/睡眠；血量特动优先于条件特动。",
        "标记 → Reginleiv：随机属性大伤害乱击 + 全体强压 + 移除标记。",
        "破灭之刻：敌我双方无视属性可暴击；95% 代达罗斯之翼（1 万风伤 + BOSS 高扬）。",
        "85% 致命喷火（虚脱/灼热/驱散全部强化）；75% 计生节育（随机 2 名非主角与后排交换 + 驱散）。",
        "70% 神撃：1 万光伤 + BOSS 净化 2 个弱体 + 神光（每回合随机弱体）；55% 致命喷火（石化 + 防御 DOWN）。",
        "50% 起不再普攻；天狼星 4 次 30% 最大 HP 无属性伤害 + 驱散全部；天地鳴動/理の超越强制全体战斗不能（含后排、不可复活、无视即死回避）。",
        "30% 毁灭之刻：HP<10% 的角色回合结束死亡；神圣之音 8000 土伤 + DA/TA DOWN；欧米茄爆破水伤 + 驱散 5 个。",
        "20%/15% 完全なる破局：999,999 暗伤 + 神光/终末之光。",
        "10% 起 宇宙大爆炸：60 次随机属性乱击 + 驱散全部 + BOSS 全净化；5% 致命喷火 1 万暗伤；3%/1% 强化版宇宙大爆炸。",
        "实战还要处理 10DB 试炼与后半 333 万无属性伤害试炼；50% 的强制全灭机制需要按当期攻略处理。",
        "开天破之祈り（消耗四属光环）后，团灭超越特动不会发动，并给全队攻击/HP/格挡/DA/TA 大幅加成；代价是无法发救援和拿 SOLO 称号。",
    ),
    plays=(
        Play(
            name="手操开荒",
            tags=("手操", "开荒", "高难"),
            summary=(
                "任意属性都能进，但队伍要同时解决 10DB、333 万白字、"
                "999,999 暗伤、驱散与石化/虚脱/灼热。"
            ),
            job="帕拉丁 / 斯巴达 / 愈神（按属性选）",
            job_note=(
                "优先选能给 100% cut、格挡、回复或预防盾的职业；"
                "具体职业按你的属性与武器盘调整。"
            ),
            checks=(
                "10 个弱体试炼：带足破防/弱体赋予，进 50% 前解掉。",
                "333 万无属性伤害试炼：后半需要高爆发奥义/追击，或 100% cut 硬吃。",
                "999,999 暗伤（完全なる破局）：需要 100% cut/格挡或极高 HP。",
                "驱散 BOSS 的神光/终末之光/高扬；净化/预防盾应对石化、虚脱、灼热、亡灵化、DA DOWN。",
                "75% 计生节育会交换 2 名非主角与后排，后排要带功能角色。",
                "50% 天地鳴動/理の超越会强制全灭且不可复活，必须在触发前压过血线或按当期打法处理。",
            ),
            tips=(
                "6 人常见分工是 2 土 1 水 1 光 1 风 1 火；火位负责解试炼，最后 10% 由风水爆发。",
                "这个本没有固定 wiki 配队，先按机制需求选人，再按属性微调。",
            ),
        ),
        Play(
            name="FA 周回",
            tags=("FA", "周回"),
            summary=(
                "现代高配可以 FA，但需要能处理 333 万白字与 50% 强制全灭；"
                "低配不建议直接 FA。"
            ),
            job="魔导潜士 / 起源巫师（按属性示例）",
            job_note="以高 HP、驱散、回复和奥义循环为主；具体职业看属性和盘子。",
            checks=(
                "必须能稳定处理 333 万无属性伤害试炼。",
                "必须能应对 50% 的强制全灭机制，否则 FA 会直接团灭。",
                "驱散、净化、预防盾要覆盖神光/终末之光与石化/虚脱/灼热。",
            ),
            tips=(
                "有土属性纯 FA 与暗/水 solo 记录，但都属于高配；先确认硬件再抄。",
                "开天破之祈り可以跳过团灭超越特动，是低配 FA/开荒最直接的救济。",
            ),
        ),
        Play(
            name="solo",
            tags=("solo", "手操"),
            summary="暗/水/土都有 solo 记录，核心是高频驱散、100% cut、白字处理和高 HP。",
            job="按属性选高难职业",
            job_note="solo 更看重生存与机制处理，不追求单一爆发。",
            checks=(
                "10DB 与 333 万白字必须能独立解决。",
                "完全なる破局要有 100% cut/格挡或足够 HP。",
                "后排要能应对 75% 换人，并准备复活/即死回避。",
            ),
            tips=("solo 视频里的角色和盘子时效性很强，建议先看当期视频再决定。",),
        ),
    ),
    notes=(
        "极巴没有 wiki 攻略配队，这里只给机制与打法要求；角色请按机制需求选。",
        "极巴的属性不是限制，光暗前 10% 有抗性但会随血量下降。",
    ),
)


MUGEN = Raid(
    key="Boss/无限HL",
    aliases=("无限", "无限HL", "ムゲン", "mugen", "无限龙"),
    title="无限HL",
    element="火",
    counter="水",
    rank="200",
    party_size=6,
    difficulty="高难 / 手操",
    level="275",
    hp="18亿（70% 回满，实质约 23.4 亿）",
    mechanics=(
        "火属性，6 人，Lv275；水属性以外角色入场强制战斗不能（含后排、复活不可）。",
        "一阶段 HP 18 亿；第一次降到 70% 以下会回满 100% 并进入二阶段，实质总血量约 23.4 亿。",
        "开场 20 层灭尽（消去不可）：每层攻击/防御 +5%；解除架势技掉 1 层。",
        "一阶段满豆：无尽打击（30 次伤害解除，10 次火乱击 + 强化短缩）；不可计量（5 次技能解除，10 次火乱击 + 气绝）。",
        "二阶段普攻全体化，并获得攻击/防御/DA/TA UP、火属性追击、伤害上升；特动后追加一次普攻。",
        "预兆判定：上回合对 BOSS 伤害不足 1000 万 → 巨力·爆发（全体 10 万固定火伤 + 强压无法回复 HP + 复活不可）；全队受伤合计 3 万以上 → 无尽·冲击（10 次火乱击，必中，奥义 -200%/气绝/强化短缩）。",
        "50%/25% 会连续触发巨力·爆发；预兆回合 BOSS 常驻无敌/完全回避，别把爆发打进预兆。",
        "70% 回满会导致打进 70% 的贡献归零；自发/修车时注意别在回满前把伤害打空。",
    ),
    plays=(
        Play(
            name="奥义轴（剑豪 / 圣骑士）",
            tags=("手操", "高难", "奥义轴"),
            summary="水属性奥义循环，先解灭尽层数，再靠奥义和月相打二阶段。",
            job="剑豪 / 圣骑士",
            job_note="剑豪主手飞鸽/薛定谔；圣骑士主手命运无常。",
            variants=(
                Variant(
                    name="剑豪 瓦姬拉 / 瓦姆杜斯 / 哈泽丽拉",
                    job="剑豪",
                    members=(VAJRA_WATER, WAMDUS_WATER, HAZEL_WATER),
                    backline=(AN_WATER, UNO),
                    note="攻略原编成；瓦姆杜斯可换安（水）或乌诺，哈泽丽拉负责满月与回复。",
                ),
                Variant(
                    name="圣骑士 瓦姬拉 / 莉莉 / 卡托尔",
                    job="圣骑士",
                    members=(VAJRA_WATER, LILY_WATER, KATOL),
                    backline=(AN_WATER, UNO),
                    note="命运无常圣骑士；莉莉/卡托尔延长火属性伤害减免，防御向可换安/乌诺。",
                ),
                Variant(
                    name="圣骑士 瓦姬拉 / 波塞冬 / 路西欧（泳装）",
                    job="圣骑士",
                    members=(VAJRA_WATER, POSEIDON, LUCIO_WATER),
                    backline=(HAZEL_WATER, AN_WATER),
                    note="波塞冬偏爆发；路西欧/哈泽丽拉偏回复与奥义循环。",
                ),
            ),
            substitutes=((WAMDUS_WATER.cid, (AN_WATER, UNO)),),
            rotation=(
                "一阶段优先解灭尽层数，别只毛贡献；打到 70% 前留好爆发，避免回满后贡献归零。",
                "二阶段保持每回合 1000 万以上伤害、全队受伤低于 3 万；50%/25% 前留奥义/召唤。",
                "巨力·爆发用格挡/减伤/100% cut 处理；无尽·冲击尽量用预防盾/弱体免疫减少气绝影响。",
            ),
            checks=(
                "非水属性入场即死，后排也必须水属性。",
                "预兆回合 BOSS 无敌/完全回避；不要把奥义或爆发打进预兆。",
                "巨力·爆发是 10 万固定伤害 + 强压，普通减伤不够，必须 cut/格挡。",
            ),
            tips=("一阶段 70% 回满是这个本最容易白打贡献的地方。",),
        ),
        Play(
            name="通常轴（维京 / 星遗猎手）",
            tags=("手操", "高难", "通常轴"),
            summary="普攻/追击为主的跑T队，一阶段毛贡献快，但修车能力较弱。",
            job="维京 / 星遗猎手",
            job_note="维京主手命运无常；星遗猎手主手赫拉斯瓦尔格尔。",
            variants=(
                Variant(
                    name="维京 莉莉 / 兰斯洛特 / 波塞冬",
                    job="维京",
                    members=(LILY_WATER, LANCELOT_WATER, POSEIDON),
                    backline=(KATOL, AN_WATER),
                    note="莉莉以外可用卡托尔替代；一阶段跑速快，但别只毛贡献不解灭尽。",
                ),
                Variant(
                    name="星遗猎手 路西欧（泳装） / 艾丽卡 / 格温（水）",
                    job="星遗猎手",
                    members=(LUCIO_WATER, ERIKA, GWYN_WATER),
                    backline=(HAZEL_WATER, KATOL),
                    note="顶配射程足；格温用于狩猎玩法爆发，辅助按行动轴换成芙莉亚/朱丽叶/夏托拉等。",
                ),
            ),
            substitutes=((LILY_WATER.cid, (KATOL,)),),
            rotation=(
                "一阶段注意跑速：灭尽层数太高会让二阶段很难受。",
                "二阶段维持受伤 <3 万，巨力·爆发用 100% cut/格挡；波塞冬队普攻占比高，注意奥义回转。",
            ),
            checks=(
                "非水属性入场即死。",
                "一阶段毛贡献过快会导致队友技能/召唤没暖机，野队慎用。",
                "二阶段预兆回合无敌/完全回避，别把普攻追击打进预兆。",
            ),
        ),
    ),
    notes=(
        "机制与配队来自中文 wiki「无限HL」页面（攻略写于 2023-06，2026 仍以奥义/通常两轴为主）。",
        "这里只给角色与职业，不含武器盘/召唤石；具体盘子按水属性奥义或通常盘调整。",
    ),
)


SIEGFRIED = Raid(
    key="Boss/齐格飞HL",
    aliases=("齐格飞", "齐格飞HL", "齐格弗里德", "ジークフリート", "siegfried"),
    title="齐格飞HL",
    element="土",
    counter="风",
    rank="200",
    party_size=6,
    difficulty="高难 / 手操",
    level="275",
    hp="20亿",
    mechanics=(
        "土属性，6 人，Lv275；风属性以外角色入场强制战斗不能（含后排、复活不可）。",
        "常驻被动：每回合损失 99,999 HP；必定 DA；攻击/防御 +100%。",
        "黑龙的霸爪（最大 10 层）：每层伤害上升 1000；黑龙的护鳞（最大 10 层）：单次属性伤害上限从 300 万起，每层 -30 万，10 层只剩 30 万。",
        "回合内 BOSS 受到超过 19 次伤害，或全队未攻击/全队蹲防时，较低层数的霸爪/护鳞 +1；两者都到 10 层会强制全灭（不可复活）。",
        "满豆/75%/25% 苦痛之牙：12 次土乱击（必中/无视 cut）+ 技能 CD 延长 2~3 回合 + 奥义 -200% + 强化短缩 + 复活不可；按霸爪/护鳞层数追加效果。",
        "2+4 的倍数回合「计谋」：使用 3 个回复技能解除；未解除会给 BOSS 攻击/TA/土追击 + 2 层霸爪，全队技能 CD -1，特动后追加普攻。",
        "4+4 的倍数回合「剑刃」：使用 3 个弱体技能解除；未解除会给 BOSS 受伤转水/水 cut 50%/弱体耐性 UP + 2 层护鳞，全队技能 CD -1。",
        "解除预兆会降低霸爪/护鳞层数并回血；50% 谵妄会重置全部召唤 CD。",
    ),
    plays=(
        Play(
            name="技伤轴（圣骑士）",
            tags=("手操", "高难", "技伤轴"),
            summary="高频技能伤害 + 弱体/驱散，靠妮欧和埃斯塔利奥拉处理剑刃预兆。",
            job="圣骑士",
            job_note="主手牧神节或真·黄木天之箭；武器盘常用伊维亚之喙叠技伤。",
            variants=(
                Variant(
                    name="圣骑士 巫妖（风） / 厄倪俄（风） / 妮欧",
                    job="圣骑士",
                    members=(LICH_WIND, ENYO_WIND, NIO),
                    backline=(ESTARRIOLA, SERUEL),
                    note="妮欧负责弱体预兆；没有妮欧用瑟蕾菲拉，周五可用 U·星期五小姐。",
                ),
                Variant(
                    name="圣骑士 巫妖（风） / 厄倪俄（风） / 埃斯塔利奥拉",
                    job="圣骑士",
                    members=(LICH_WIND, ENYO_WIND, ESTARRIOLA),
                    backline=(NIO, U_FRIDAY),
                    note="更偏驱散；剑刃未解除时靠高频驱散缩短水属性转换/弱体耐性 UP。",
                ),
            ),
            substitutes=(
                (NIO.cid, (SERUEL,)),
                (ESTARRIOLA.cid, (U_FRIDAY,)),
            ),
            rotation=(
                "2+4 回合用 3 个回复技能解计谋；4+4 回合用 3 个弱体技能解剑刃。",
                "苦痛之牙用崇高庇护/元素盾墙/100% cut 无伤过，避免吃到 CD 延长。",
                "剑刃没解掉时优先驱散 BOSS 的水属性转换/水 cut/弱体耐性，别硬打。",
            ),
            checks=(
                "非风属性入场即死。",
                "霸爪/护鳞任一先到 10 层都会加速团灭；两只都 10 层直接强制全灭。",
                "每回合 >19 次伤害会推高较低层数，技伤轴要更勤解预兆。",
            ),
            tips=("技伤轴单回合大伤害被护鳞锁得很厉害，别用奥义队思路硬套。",),
        ),
        Play(
            name="通常轴（圣骑士 · 雷霆破碎）",
            tags=("手操", "高难", "通常轴"),
            summary="雷霆破碎/虚诈终末的普攻队，靠援护/格挡和妮欧九界繁荣打输出。",
            job="圣骑士",
            job_note="主手雷霆破碎或附魔虚诈之挂链的终末之神器；可用飞天。",
            variants=(
                Variant(
                    name="圣骑士 伊维亚（风） / 可露瓦（风） / 娜尔梅亚（风）",
                    job="圣骑士",
                    members=(EWIYAR_WIND, KORWA_WIND, NARMAYA_WIND),
                    backline=(NIO, ESTARRIOLA),
                    note="伊维亚/可露瓦辅助，娜尔梅亚输出；核心仍是妮欧技能4九界繁荣。",
                ),
                Variant(
                    name="圣骑士 伊维亚（风） / 妮欧 / 娜尔梅亚（风）",
                    job="圣骑士",
                    members=(EWIYAR_WIND, NIO, NARMAYA_WIND),
                    backline=(ESTARRIOLA, SERUEL),
                    note="妮欧进前排，九界繁荣给 TA/风追击/静谧幻奏，直接压掉一回合伤害。",
                ),
            ),
            substitutes=((NIO.cid, (SERUEL,)),),
            rotation=(
                "计谋用回复技能解，剑刃用弱体技能解；解不掉时优先保命和驱散。",
                "苦痛之牙用崇高庇护/元素盾墙/100% cut 过；连续满豆时第二次伤害较低但 CD 延长更烦。",
            ),
            checks=(
                "非风属性入场即死。",
                "全队蹲防也会让霸爪/护鳞 +1，别用全 Guard 拖回合。",
                "50% 谵妄会重置召唤 CD，召唤要留到关键预兆。",
            ),
        ),
        Play(
            name="混伤轴（圣骑士）",
            tags=("手操", "高难", "混伤轴"),
            summary="通常轴与技伤轴混合，用雷霆破碎 + 巫妖/妮欧/伊维亚兼顾输出与预兆处理。",
            job="圣骑士",
            job_note="主手雷霆破碎；角色按技伤/通常两种核心混编。",
            variants=(
                Variant(
                    name="圣骑士 巫妖（风） / 妮欧 / 伊维亚（风）",
                    job="圣骑士",
                    members=(LICH_WIND, NIO, EWIYAR_WIND),
                    backline=(ESTARRIOLA, NARMAYA_WIND),
                    note="巫妖补技伤，妮欧处理弱体预兆，伊维亚辅助通常轴。",
                ),
            ),
            substitutes=((NIO.cid, (SERUEL,)),),
            rotation=(
                "按预兆类型切换输出：技伤预兆靠巫妖/妮欧，通常预兆靠伊维亚/娜尔梅亚。",
                "苦痛之牙和剑刃的处理同前；优先保证预兆能解。",
            ),
            checks=(
                "非风属性入场即死。",
                "混伤轴不要两边都半套；至少保证 3 回复技能和 3 弱体技能能按时交。",
            ),
        ),
    ),
    notes=(
        "机制与配队来自中文 wiki「齐格飞HL」页面（攻略写于 2023-06，2026 仍以技伤/通常/混伤三轴为主）。",
        "Boss 尚未入库，副本等级/HP 等静态信息以攻略库为准；角色只给职能，不含武器盘。",
    ),
)


COSMOS_RAID = Raid(
    key="Boss/科斯莫斯HL",
    aliases=("科斯莫拉", "科斯莫斯", "科斯莫斯HL", "コスモス", "cosmos"),
    title="科斯莫斯HL",
    element="光",
    counter="暗",
    rank="200",
    party_size=6,
    difficulty="高难 / 手操",
    level="275",
    hp="20亿",
    mechanics=(
        "光属性，6 人，Lv275；暗属性以外角色入场强制战斗不能（含后排、复活不可）。",
        "独有系统「调停之力」共 20 阶，中间为 0，左赤 10 / 右青 10；单段伤害 >300 万向赤 +1，每 10 次伤害向青 +1。",
        "BOSS 被动：调停越偏青，自身受伤减免越高；越偏赤，普攻乱击次数越多。",
        "满豆技获得 1 层「调停」（最大 3 层）；3 层触发终极爆破，强制全灭（无视自动复活）；预兆回合 BOSS 常驻无敌。",
        "赤 4~青 4：双重咆哮（30 次伤害解除，4 次光乱击 + 影化，BOSS 攻击 UP，向赤 +2）；风暴调谐（8 个弱体解除，全体 10 倍光伤 + 奥义 -200%，BOSS 暗 cut 50%，向青 +2）。",
        "赤 >4：双重咆哮（40 次伤害解除，4 次光乱击 + 2 倍火伤，BOSS 攻击/光追击/防御 UP，向赤 +4）；风暴调谐（4 次攻击技能解除，全体 10 倍光伤 + 2 倍火伤，BOSS 暗 cut 50%/TA UP，向赤 +4）。",
        "青 >4：双重咆哮（5 次奥义解除，4 次光乱击 + 2 倍水伤，驱散全部/影化/受伤上升/攻击 DOWN，向青 +4）；风暴调谐（10 个弱体解除，全体 10 倍光伤 + 2 倍水伤，奥义 -200%/技能 CD 延长，向青 +4）。",
        "75%/50%/25% 活性爆破：15 次光乱击（2 倍/次，必中/无视 cut）+ 弱体/驱散/奥义 -200%；75% 向赤 8，25% 向青 8；预兆中无敌。",
        "调停 3 层时可用别西卜召唤（暗伤 + 300 万无属性）向赤移 2 阶；血量特动会施影化，尽量无伤或用弱体免疫覆盖。",
        "不要让全队 Guard 导致调停失衡；尽量把调停保持在中间区间。",
    ),
    plays=(
        Play(
            name="通常轴（狂战士 · 零 / 尼娅）",
            tags=("手操", "高难", "通常轴"),
            summary="普攻与单段技伤把调停推向赤，零的白眼视处理血量预兆。",
            job="狂战士",
            job_note="零技能4永久誓言；尼娅领域提供暗属性追击/攻击 UP；武器盘可用埃列什基伽勒。",
            variants=(
                Variant(
                    name="狂战士 零 / 尼娅 / 哈鲁特&马鲁特（暗）",
                    job="狂战士",
                    members=(ZERO, NIA, HALLUEL_DARK),
                    backline=(FEDIEL, SHIS_DARK),
                    note="哈鲁特&马鲁特提供攻击大幅 UP；没有时用巫妖（暗）补输出。",
                ),
                Variant(
                    name="狂战士 零 / 尼娅 / 巫妖（暗）",
                    job="狂战士",
                    members=(ZERO, NIA, LICH_DARK),
                    backline=(HALLUEL_DARK, FEDIEL),
                    note="更偏稳定的输出/辅助；调停平衡靠普攻和单段技伤微调。",
                ),
            ),
            substitutes=((HALLUEL_DARK.cid, (LICH_DARK,)),),
            rotation=(
                "偏青时打奥义/丢召唤把调停拉回；偏赤时关奥义，用普攻/多段技能推青。",
                "调停 3 层时用别西卜召唤向赤移 2 阶，避免终极爆破。",
                "血量特动用零技能3白眼视、维拉/弱体免疫覆盖，尽量无伤过影化。",
            ),
            checks=(
                "非暗属性入场即死。",
                "调停 3 层终极爆破是强制全灭，无视自动复活；必须提前清层。",
                "75%/50%/25% 活性爆破是 15 次必中乱击，注意 cut/HP。",
            ),
        ),
        Play(
            name="奥义轴（混沌领主 / 剑豪）",
            tags=("手操", "高难", "奥义轴"),
            summary="奥义与召唤把调停推向赤，菲迪埃尔/尼娅提供领域与生存。",
            job="混沌领主 / 剑豪",
            job_note="混沌领主更稳；剑豪要注意关奥义平衡调停。",
            variants=(
                Variant(
                    name="混沌领主 菲迪埃尔（暗） / 尼娅 / 哈鲁特&马鲁特（暗）",
                    job="混沌领主",
                    members=(FEDIEL, NIA, HALLUEL_DARK),
                    backline=(ZERO, SHIS_DARK),
                    note="菲迪埃尔领域/屏障；血量预兆开技能1厄咒冥葬，25% 后多用召唤平衡。",
                ),
                Variant(
                    name="剑豪 菲迪埃尔（暗） / 尼娅 / 伊尔莎（浴衣）",
                    job="剑豪",
                    members=(FEDIEL, NIA, ILZA_DARK),
                    backline=(ZERO, LICH_DARK),
                    note="剑豪奥义推赤，伊尔莎辅助平衡调停；25% 后靠召唤把条拉回。",
                ),
            ),
            rotation=(
                "奥义/召唤伤害把调停推向赤；普攻/多段技能推向青，按当前区间切换。",
                "菲迪埃尔技能1在血量预兆开，屏障 + 弱体免疫覆盖影化。",
                "25% 活性爆破后多丢召唤平衡调停；不要让调停留在一端。",
            ),
            checks=(
                "非暗属性入场即死。",
                "剑豪关奥义/开奥义要跟着调停走，不能一直全开。",
                "终极爆破 3 层全灭；活性爆破 15 次乱击必中。",
            ),
        ),
    ),
    notes=(
        "机制与配队来自中文 wiki「科斯莫斯HL」页面（攻略写于 2023-06，2026 仍以通常/奥义两轴为主）。",
        "用户口语「科斯莫拉」按「科斯莫斯HL」处理。",
    ),
)


AGASTIA = Raid(
    key="Boss/阿加斯提亚HL",
    aliases=("阿加斯提亚", "阿加斯提亚HL", "アガスティア", "agastia"),
    title="阿加斯提亚HL",
    element="暗",
    counter="光",
    rank="200",
    party_size=6,
    difficulty="高难 / 手操",
    level="275",
    hp="20亿",
    mechanics=(
        "暗属性，6 人，Lv275；光属性以外角色入场强制战斗不能（含后排、复活不可）。",
        "常驻领域「time」：全队技能 CD -1，但强化效果持续时间 -1（1 回合 buff 直接无效）。",
        "BOSS 普攻/特动为随机属性；每次造成伤害给目标 1 层坏兽细胞（最大 20 层，受伤上升 + 每回合 500/层）。",
        "独有 LO 条：解除预兆 +1/4；满豆预兆出现后，在 BOSS 行动前用减速（角色/武器奥义/剑豪秘剑）使其未放特动，也 +1/4。",
        "LO 满时主角获得钢电降临：Fated Chain 150 万 + 致命连锁（受伤 +20%，30 次），解除 BOSS 受伤减免，并追加 7 次攻击（2 光 + 其余 5 属，约 900 万）。",
        "一阶段 100%~41%：全领域·地狱（3 种属性伤害 / 1500 万技能伤害 / 5 次奥义解除），全体 10 倍随机属性 + 坏兽细胞层数×500 无属性。",
        "75%/60% 死神·加农炮：10 个弱体 / 30 次伤害解除；12 次乱击（3 倍/次，必中/无视 cut）+ 强压无法回复 HP 5 回合。",
        "二阶段 40%~0%：Z·死神·加农炮（6 种属性伤害解除），24 次乱击（3 倍/次，必中/无视 cut）+ 奥义减少/强化短缩/复活不可。",
        "开局阿加斯提亚光束约 5 万全体伤害，并给 BOSS 约 30 万受伤减免；需要 LO 满后的致命连锁解除。",
    ),
    plays=(
        Play(
            name="调谐减速轴（摇滚新星）",
            tags=("手操", "高难", "减速轴"),
            summary="用调谐/减速快速填 LO 条，丢出致命连锁后转输出。",
            job="摇滚新星",
            job_note="主手调谐；8~10T 填满 LO 条，靠 Fated Chain 解受伤减免。",
            variants=(
                Variant(
                    name="摇滚新星 诺亚（光） / 尤妮（光） / 维拉（光）",
                    job="摇滚新星",
                    members=(NOA, YUNI, VIRA_LIGHT),
                    backline=(AGLOVAL_LIGHT, MAKIRA_LIGHT),
                    note="维拉技能1/尤妮援护处理 60 次预兆；10 弱体预兆用召唤补。",
                ),
                Variant(
                    name="摇滚新星 诺亚（光） / 尤妮（光） / 阿古罗瓦尔（光）",
                    job="摇滚新星",
                    members=(NOA, YUNI, AGLOVAL_LIGHT),
                    backline=(VIRA_LIGHT, KUBIRA),
                    note="维拉换输出；解除受伤减免后用技伤角色打爆发。",
                ),
            ),
            rotation=(
                "每回合用减速/剑豪秘剑把 LO 条推到满；LO 满后立刻 Fated Chain 解受伤减免。",
                "60%/75% 的 12 次乱击用维拉/尤妮援护或 100% cut；10 弱体预兆用召唤补。",
                "40% 后需要 6 种属性伤害，靠 Fated Chain 或科斯莫斯等角色处理。",
            ),
            checks=(
                "非光属性入场即死。",
                "坏兽细胞最多 20 层，别拖太多回合。",
                "BOSS 受伤减免约 30 万，没解掉前输出会很低。",
            ),
        ),
        Play(
            name="剑豪芬芙轴",
            tags=("手操", "高难", "奥义轴"),
            summary="剑豪 + 芬芙限界超越奥义减速，每 2T 丢致命连锁；40% 后靠科斯莫斯解满豆。",
            job="剑豪",
            job_note="主手无铭金重；召唤优先奥义值充能（植松伸夫/辉夜等）。",
            variants=(
                Variant(
                    name="剑豪 尤妮（光） / 芬芙（光） / 涅槃（光）",
                    job="剑豪",
                    members=(YUNI, FIF, NEHAN),
                    backline=(NOA, COSMOS),
                    note="涅槃狼汤可做永续奥义，DPS 较低但稳定，需要高防御盘。",
                ),
                Variant(
                    name="剑豪 尤妮（光） / 芬芙（光） / 科斯莫斯（光）",
                    job="剑豪",
                    members=(YUNI, FIF, COSMOS),
                    backline=(NEHAN, VIRA_LIGHT),
                    note="40% 后科斯莫斯奥义可解满豆预兆，减少后 40% 压力。",
                ),
            ),
            rotation=(
                "芬芙奥义减速填 LO；LO 满丢 Fated Chain，约每 2T 一次。",
                "60% 的 60 次预兆可用尤妮技能3中断（消耗 10 层爱子之愿）。",
                "40% 后每回合需要 6 属伤害，优先用 Fated Chain/科斯莫斯奥义。",
            ),
            checks=(
                "非光属性入场即死。",
                "领域 time 会缩短 buff 持续时间，1 回合 buff 无效。",
                "强压无法回复 HP 期间不要硬吃连续特动。",
            ),
        ),
    ),
    notes=(
        "机制与配队来自中文 wiki「阿加斯提亚HL」页面（攻略写于 2023-06，2024-02 有下调）。",
        "Boss 尚未入库，静态信息以攻略库为准；角色只给职能，不含武器盘。",
    ),
)


DIASPORA = Raid(
    key="Boss/迪亚斯珀拉HL",
    aliases=("迪亚斯珀拉", "迪亚斯珀拉HL", "ディアスポラ", "diaspora"),
    title="迪亚斯珀拉HL",
    element="水",
    counter="土",
    rank="200",
    party_size=6,
    difficulty="高难 / 手操",
    level="275",
    hp="20亿",
    mechanics=(
        "水属性，6 人，Lv275；土属性以外角色入场强制战斗不能（含后排、复活不可）。",
        "常驻耐性获得机构/弱体必中：普攻累计 3000 万 → α +10%；技能伤害 3000 万 → β +10%；奥义伤害 3000 万 → γ +10%。",
        "任一活性到 100% 触发紧急回复系统；解除后进入二阶段，并获得对应状态：α 普攻伤害 -90%/TA/伤害上升；β 技伤 -90%/再生 313 万/反射 2021；γ 奥伤 -90%/高扬/特动时 10111 无属性。",
        "开场离散崩坏：约 6.3 万水伤 + 全队离散崩坏（每回合按回合数×0.35% 最大 HP 掉血）+ BOSS 锁血 51% + 无敌。",
        "一阶段满豆殲滅指示『傾星放射』：37 次伤害 / 11 个弱体解除；5 次水乱击 + 2 种弱体 + BOSS 2 种强化；解除时 BOSS 受 1001.1010 万无属性。",
        "6 的倍数回合回生增殖：2441.1017 万伤害解除；BOSS 回血 3000 万 + 净化 2 个弱体。",
        "紧急回复系统：97 次伤害解除；预兆中 BOSS 不可攻击、再生 1001 万、防御大幅 UP、伤害上限 10111；解除时解除无敌并获得对应活性状态。",
        "二阶段殲滅命令『蓋星臨界』：37 次伤害 / 11 个弱体解除；全体 10 倍风伤 + 3 种弱体 + BOSS 3 种强化；解除时 1001.1010 万无属性。",
        "解除紧急回复的下一回合自坏因子：全体 10 倍风伤 + 自坏因子（每回合攻击/防御 DOWN）。",
        "30%/10% 虚数胧核：3011.0141 万伤害解除；全体 10 倍风伤 + 弱体数×10000 无属性。",
    ),
    plays=(
        Play(
            name="自发 奥义轴（γ100）",
            tags=("手操", "高难", "自发", "奥义轴"),
            summary="先用奥义队把 γ 活性打满，再发救援；这是最常见的开车方式。",
            job="剑豪",
            job_note="主手土属性无铭金重；武器盘终末讴歌 + 伽莱翁之颚。",
            variants=(
                Variant(
                    name="剑豪 奥克托 / 萨缇洛斯（土） / 库库鲁（土）",
                    job="剑豪",
                    members=(OKTO, SATYROS_EARTH, KUKURU_EARTH),
                    backline=(LOBELIA_EARTH, CAIM),
                    note="攻略原编成；先打 γ100 再丢救援，90% 时可存一个全队满奥义炸弹。",
                ),
                Variant(
                    name="剑豪 奥克托 / 萨缇洛斯（土） / 辛妲拉（土）",
                    job="剑豪",
                    members=(OKTO, SATYROS_EARTH, SINDALA_EARTH),
                    backline=(LOBELIA_EARTH, CAIM),
                    note="没有库库鲁时用辛妲拉；她的完全回避/全体援护也能处理部分预兆。",
                ),
            ),
            substitutes=((KUKURU_EARTH.cid, (SINDALA_EARTH,)),),
            rotation=(
                "一阶段用奥义把 γ 活性打到 100%，再发救援；发车时可写「γ100/奥义100済」。",
                "用技能/召唤补贡献，保证自己拿到掉落；90% 时存满奥义炸弹，最后一回合打出。",
                "二阶段注意 11 弱体/37 次伤害预兆，30%/10% 虚数胧核前留爆发。",
            ),
            checks=(
                "非土属性入场即死。",
                "离散崩坏每回合掉血，且 BOSS 锁血 51%；不要开场就把血线压太低。",
                "紧急回复系统需要 97 次伤害，预兆中 BOSS 伤害上限只有 10111。",
            ),
        ),
        Play(
            name="救援 通常轴（维京 / 魔导潜士）",
            tags=("手操", "高难", "救援", "通常轴"),
            summary="普攻/多段为主，靠库库鲁/辛妲拉/洛贝利亚处理弱体和预兆。",
            job="维京 / 魔导潜士",
            job_note="通常轴可用虚诈终末；库库鲁最优先，其次辛妲拉/洛贝利亚+玛琪拉。",
            variants=(
                Variant(
                    name="维京 库库鲁（土） / 辛妲拉（土） / 洛贝利亚（土）",
                    job="维京",
                    members=(KUKURU_EARTH, SINDALA_EARTH, LOBELIA_EARTH),
                    backline=(MAKIRA_EARTH, CAIM),
                    note="洛贝利亚技能2给全队 CD -3；可利用开场离散崩坏送掉前排触发后排被动3塔。",
                ),
                Variant(
                    name="魔导潜士 库库鲁（土） / 洛贝利亚（土） / 玛琪拉（土）",
                    job="魔导潜士",
                    members=(KUKURU_EARTH, LOBELIA_EARTH, MAKIRA_EARTH),
                    backline=(SINDALA_EARTH, CAIM),
                    note="更偏修车/稳定；没有库库鲁时用辛妲拉替换。",
                ),
            ),
            substitutes=((KUKURU_EARTH.cid, (SINDALA_EARTH,)),),
            rotation=(
                "二阶段每回合尽量满足 11 弱体或 37 次伤害，解除紧急回复系统。",
                "30%/10% 虚数胧核前留爆发，解除时 BOSS 会吃 1001.1010 万无属性。",
                "满豆 10 倍风伤 + 3 弱体，带足驱散/弱体免疫/减伤。",
            ),
            checks=(
                "非土属性入场即死。",
                "二阶段 BOSS 防御 30，且有风属性高伤；注意血线和弱体。",
                "不要在没有解预兆能力时硬进二阶段。",
            ),
        ),
        Play(
            name="救援 技伤轴（罗宾汉）",
            tags=("手操", "高难", "救援", "技伤轴"),
            summary="罗宾汉 + 洛贝利亚/索利茲的技伤爆发，利用被动3塔打 short window。",
            job="罗宾汉",
            job_note="召唤常用黑麒麟；利用开场离散崩坏送掉前排触发洛贝利亚后排被动3。",
            variants=(
                Variant(
                    name="罗宾汉 洛贝利亚（土） / 索利茲（土） / 玛琪拉（土）",
                    job="罗宾汉",
                    members=(LOBELIA_EARTH, SORIZ, MAKIRA_EARTH),
                    backline=(KUKURU_EARTH, CAIM),
                    note="送掉前排后洛贝利亚被动3塔生效，技能3反叛动乱给全队灾祸雷槌。",
                ),
            ),
            rotation=(
                "开场利用离散崩坏送掉前排，触发洛贝利亚被动3。",
                "在紧急回复系统内跑技能/召唤 CD，解除后用技伤爆发。",
            ),
            checks=(
                "非土属性入场即死。",
                "技伤轴需要高技伤盘和黑麒麟，低配别硬抄。",
            ),
        ),
        Play(
            name="最速 4T（狂战士 · 凯姆）",
            tags=("手操", "高难", "速刷", "通常轴"),
            summary="狂战士 + 凯姆模仿/碧卡拉再攻击的爆发套路，约 8~9T 到线。",
            job="狂战士",
            job_note="主手赫伦汀 + 野槌蛇；凯姆技能2模仿库库鲁技能1，碧卡拉技能2再攻击收尾。",
            variants=(
                Variant(
                    name="狂战士 凯姆（土） / 伊尔诺特（土） / 碧卡拉（土）",
                    job="狂战士",
                    members=(CAIM, ILNOT_EARTH, VIKALA_EARTH),
                    backline=(ALOUETTE_EARTH, ZETA_BASARA),
                    note="4T 爆发套路：凯姆模仿库库鲁技能1，碧卡拉再攻击，最后用奥义/技能收尾。",
                ),
                Variant(
                    name="狂战士 凯姆（土） / 泽塔&巴萨拉卡（土） / 阿露露梅娅（土）",
                    job="狂战士",
                    members=(CAIM, ZETA_BASARA, ALOUETTE_EARTH),
                    backline=(VIKALA_EARTH, ILNOT_EARTH),
                    note="终突凯姆把全队受伤转水，狂战士+阿露露梅娅可 FA/刷新A；通常 8~9T 到线。",
                ),
            ),
            rotation=(
                "凯姆技能2模仿库库鲁技能1（或泽塔&巴萨拉卡技能1魔法境界线），碧卡拉技能2给再攻击。",
                "4T 内把爆发打完后转入稳定循环；没有硬件不要硬玩最速。",
            ),
            checks=(
                "非土属性入场即死。",
                "最速套路依赖赫伦汀/野槌蛇/凯姆，低配容易翻车。",
                "二阶段满豆 10 倍风伤 + 弱体，注意血线。",
            ),
        ),
    ),
    notes=(
        "机制与配队来自中文 wiki「迪亚斯珀拉HL」页面（攻略写于 2023-06，2026 仍以 γ100 自发 + 救援通常/技伤为主）。",
        "自发请先把 γ 活性打到 100% 再发救援；救援不要进满血/没写 γ100 的车。",
    ),
)


RAIDS: tuple[Raid, ...] = (
    SIETE,
    LEVIATHAN,
    UBAHA,
    MUGEN,
    SIEGFRIED,
    COSMOS_RAID,
    AGASTIA,
    DIASPORA,
)

_MIN_MATCH_LEN = 2


def find_raid(query: str) -> Raid | None:
    """按别名/标题找攻略库条目；大小写不敏感，允许包含匹配。"""
    text = (query or "").strip().lower()
    if not text:
        return None
    for raid in RAIDS:
        names = (raid.title, raid.key, raid.key.removeprefix("Boss/"), *raid.aliases)
        if any(name.lower() == text for name in names):
            return raid
    for raid in RAIDS:
        names = (raid.title, raid.key, *raid.aliases)
        if any(
            len(name) >= _MIN_MATCH_LEN
            and (
                (len(text) >= _MIN_MATCH_LEN and text in name.lower())
                or name.lower() in text
            )
            for name in names
        ):
            return raid
    return None


def _short_name(name: str) -> str:
    text = (name or "").strip()
    for separator in ("（", "("):
        text = text.split(separator)[0].strip()
    return text


def _member_matches(name: str, member: Member) -> bool:
    token = _short_name(name)
    return bool(token) and (
        token == str(member.cid) or token == _short_name(member.name)
    )


def find_member_substitutes(name: str) -> dict[str, object] | None:
    """在攻略库里找某个核心角色的下位替代；同名角色优先返回有替代/备注的条目。"""
    best: dict[str, object] | None = None
    best_score = -1
    for raid in RAIDS:
        for play in raid.plays:
            rosters = [play.members]
            rosters.extend(variant.members for variant in play.variants)
            for members in rosters:
                for member in members:
                    if not _member_matches(name, member):
                        continue
                    substitutes = next(
                        (subs for cid, subs in play.substitutes if cid == member.cid),
                        (),
                    )
                    note = next(
                        (
                            text
                            for cid, text in play.substitute_notes
                            if cid == member.cid
                        ),
                        "",
                    )
                    score = (2 if substitutes else 0) + (1 if note else 0)
                    if score <= best_score:
                        continue
                    best_score = score
                    best = {
                        "raid": raid.title,
                        "play": play.name,
                        "member": member,
                        "substitutes": substitutes,
                        "note": note,
                    }
                    if substitutes and note:
                        return best
    return best
