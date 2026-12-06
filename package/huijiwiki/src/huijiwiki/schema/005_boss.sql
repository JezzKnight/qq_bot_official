CREATE TABLE IF NOT EXISTS gbf_boss (
    boss_key text PRIMARY KEY,
    title text NOT NULL DEFAULT '',
    element text NOT NULL DEFAULT '',
    level text NOT NULL DEFAULT '',
    hp text NOT NULL DEFAULT '',
    defense text NOT NULL DEFAULT '',
    ct text NOT NULL DEFAULT '',
    weak_resist jsonb NOT NULL DEFAULT '[]'::jsonb,
    preamble text NOT NULL DEFAULT '',
    party_size text NOT NULL DEFAULT '',
    rank text NOT NULL DEFAULT '',
    drops text NOT NULL DEFAULT '',
    boss_id bigint NOT NULL DEFAULT 0,
    boss_name text NOT NULL DEFAULT '',
    info jsonb NOT NULL DEFAULT '{}'::jsonb,
    updated_at timestamp with time zone NOT NULL DEFAULT now()
);
COMMENT ON TABLE gbf_boss IS 'Boss/副本机制：来自 Boss/xxx 页的 BOSS信息 与 特动表';
COMMENT ON COLUMN gbf_boss.boss_key IS '页面名（Boss/xxx）；以此作为主键';
COMMENT ON COLUMN gbf_boss.weak_resist IS '弱体耐性状态列表';
COMMENT ON COLUMN gbf_boss.info IS 'BOSS信息模板的其余字段（门票/地点/前置等）';

CREATE TABLE IF NOT EXISTS gbf_boss_action (
    boss_key text NOT NULL REFERENCES gbf_boss(boss_key) ON DELETE CASCADE,
    sort integer NOT NULL,
    phase text NOT NULL DEFAULT '',
    trigger text NOT NULL DEFAULT '',
    name_chs text NOT NULL DEFAULT '',
    name_jp text NOT NULL DEFAULT '',
    body text NOT NULL DEFAULT '',
    PRIMARY KEY (boss_key, sort)
);
COMMENT ON TABLE gbf_boss_action IS '特动：每个满豆/血量触发技的名称、阶段与效果文本';
COMMENT ON COLUMN gbf_boss_action.trigger IS '触发时机参数名（满豆1 / 特动2…）';
COMMENT ON COLUMN gbf_boss_action.body IS '效果原文（已把 {{s|…}} 等模板压成 [s] 文本）';
