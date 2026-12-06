CREATE TABLE IF NOT EXISTS gbf_job (
    job_key text PRIMARY KEY,
    name text NOT NULL DEFAULT '',
    jp_cost text NOT NULL DEFAULT '',
    desc_chs text NOT NULL DEFAULT '',
    base_da text NOT NULL DEFAULT '',
    base_ta text NOT NULL DEFAULT '',
    weapon_id text NOT NULL DEFAULT '',
    mastery text NOT NULL DEFAULT '',
    level_total text NOT NULL DEFAULT '',
    support text NOT NULL DEFAULT '',
    info jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamp with time zone NOT NULL DEFAULT now()
);
COMMENT ON TABLE gbf_job IS '主角职业：来自 职业名 页面（如 剑圣）的 {{职业信息}}';
COMMENT ON COLUMN gbf_job.job_key IS '职业页标题，同时就是职业中文名';
COMMENT ON COLUMN gbf_job.weapon_id IS '职业得意武器 id（对应 gbf_weapon.weapon_id）';
COMMENT ON COLUMN gbf_job.mastery IS '精通奖励文本';

CREATE TABLE IF NOT EXISTS gbf_job_skill (
    job_key text NOT NULL REFERENCES gbf_job(job_key) ON DELETE CASCADE,
    kind text NOT NULL DEFAULT 'normal',
    sort integer NOT NULL,
    name_chs text NOT NULL DEFAULT '',
    name_jp text NOT NULL DEFAULT '',
    icon text NOT NULL DEFAULT '',
    cd text NOT NULL DEFAULT '',
    description text NOT NULL DEFAULT '',
    learn text NOT NULL DEFAULT '',
    category text NOT NULL DEFAULT '',
    PRIMARY KEY (job_key, kind, sort)
);
COMMENT ON TABLE gbf_job_skill IS '职业技能：普通技能与 Limit 技能';
COMMENT ON COLUMN gbf_job_skill.kind IS 'normal（技能）/ limit（Limit技能）';
COMMENT ON COLUMN gbf_job_skill.cd IS '使用间隔（可能是「由主手武器决定」这类文本）';
