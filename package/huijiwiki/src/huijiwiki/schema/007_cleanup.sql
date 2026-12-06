-- 007_cleanup.sql
-- 1) 皮肤不再入库：新闻里的「新皮肤」只做文字提示，不再建表。
DROP TABLE IF EXISTS gbf_skin;

-- 2) 补齐 Boss / 职业相关列注释（005、006 只注了部分列）。
COMMENT ON COLUMN gbf_boss.title IS 'Boss 页标题，如 Boss/迦楼罗HL';
COMMENT ON COLUMN gbf_boss.element IS '属性：火/水/风/土/光/暗，取自 {{BOSS信息|属性颜色}}';
COMMENT ON COLUMN gbf_boss.level IS '推荐等级（可能为空）';
COMMENT ON COLUMN gbf_boss.hp IS 'HP 数值文本，保留千分位';
COMMENT ON COLUMN gbf_boss.defense IS '防御值';
COMMENT ON COLUMN gbf_boss.ct IS 'CT 槽，◆ 的个数';
COMMENT ON COLUMN gbf_boss.preamble IS '特动表前的说明（如「不进行通常攻击」）';
COMMENT ON COLUMN gbf_boss.party_size IS '参战人数';
COMMENT ON COLUMN gbf_boss.rank IS '开放查询的 Rank 要求';
COMMENT ON COLUMN gbf_boss.drops IS '主要掉落文本';
COMMENT ON COLUMN gbf_boss.boss_id IS 'Boss 内部 id，取自特动表 {{Boss|id|名字}}';
COMMENT ON COLUMN gbf_boss.boss_name IS 'Boss 内部名（日文），取自特动表 {{Boss|id|名字}}';
COMMENT ON COLUMN gbf_boss.updated_at IS '该行最近一次抓取时间';

COMMENT ON COLUMN gbf_boss_action.boss_key IS '所属 Boss，外键指向 gbf_boss.title';
COMMENT ON COLUMN gbf_boss_action.sort IS '同一 Boss 内的顺序';
COMMENT ON COLUMN gbf_boss_action.phase IS '阶段标记，如 100%~41% / 25%以后';
COMMENT ON COLUMN gbf_boss_action.name_chs IS '特动中文名';
COMMENT ON COLUMN gbf_boss_action.name_jp IS '特动日文名';

COMMENT ON COLUMN gbf_job.name IS '职业中文名（等于页面标题）';
COMMENT ON COLUMN gbf_job.jp_cost IS '解锁所需 JP';
COMMENT ON COLUMN gbf_job.desc_chs IS '职业说明（中文）';
COMMENT ON COLUMN gbf_job.base_da IS '基础 DA（二连击率）';
COMMENT ON COLUMN gbf_job.base_ta IS '基础 TA（三连击率）';
COMMENT ON COLUMN gbf_job.level_total IS '级别奖励总计';
COMMENT ON COLUMN gbf_job.support IS '应援效果';
COMMENT ON COLUMN gbf_job.info IS '职业页 {{职业信息}} 的原始键值（已压平）';
COMMENT ON COLUMN gbf_job.updated_at IS '该行最近一次抓取时间';

COMMENT ON COLUMN gbf_job_skill.job_key IS '所属职业，外键指向 gbf_job.job_key';
COMMENT ON COLUMN gbf_job_skill.sort IS '同一类别内的顺序';
COMMENT ON COLUMN gbf_job_skill.name_chs IS '技能中文名';
COMMENT ON COLUMN gbf_job_skill.name_jp IS '技能日文名';
COMMENT ON COLUMN gbf_job_skill.icon IS '技能图标文件名';
COMMENT ON COLUMN gbf_job_skill.description IS '技能效果（已压平 wikitext）';
COMMENT ON COLUMN gbf_job_skill.learn IS '习得条件（如「职业等级 1」）';
COMMENT ON COLUMN gbf_job_skill.category IS '技能类别（如「主动技能」「Limit 技能」）';
