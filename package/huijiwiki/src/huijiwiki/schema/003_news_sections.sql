-- 更新记录支持更多分节类型：皮肤表 + 条目上的名字/变体提示。
CREATE TABLE IF NOT EXISTS gbf_skin (
    skin_id bigint PRIMARY KEY,
    character_id bigint NOT NULL DEFAULT 0,
    name_chs text NOT NULL DEFAULT '',
    name_jp text NOT NULL DEFAULT '',
    category text NOT NULL DEFAULT '',
    comment text NOT NULL DEFAULT '',
    source text NOT NULL DEFAULT '',
    search_text text NOT NULL DEFAULT '',
    data jsonb
);

CREATE INDEX IF NOT EXISTS idx_gbf_skin_character ON gbf_skin (character_id);
CREATE INDEX IF NOT EXISTS idx_gbf_skin_search
    ON gbf_skin USING gin (search_text gin_trgm_ops);

ALTER TABLE gbf_news_item ADD COLUMN IF NOT EXISTS name_hint text NOT NULL DEFAULT '';
ALTER TABLE gbf_news_item ADD COLUMN IF NOT EXISTS variant text NOT NULL DEFAULT '';

COMMENT ON TABLE gbf_skin IS 'GBF 皮肤：来自 Data:皮肤.tabx，id 以 37 开头并关联角色';
COMMENT ON COLUMN gbf_skin.skin_id IS '皮肤 id，例如 3710162000';
COMMENT ON COLUMN gbf_skin.character_id IS '对应角色 id，例如 3122（尤里乌斯）';
COMMENT ON COLUMN gbf_skin.name_chs IS '中文皮肤名，例如 高贵燕尾蝶';
COMMENT ON COLUMN gbf_skin.name_jp IS '日文皮肤名';
COMMENT ON COLUMN gbf_skin.category IS '主题分类，例如 周年 / 新春 / 圣诞节';
COMMENT ON COLUMN gbf_skin.comment IS '备注，通常是角色名';
COMMENT ON COLUMN gbf_skin.source IS '获取方式';
COMMENT ON COLUMN gbf_skin.search_text IS '检索用文本（名字/角色/备注）';
COMMENT ON COLUMN gbf_skin.data IS '原始行';

COMMENT ON COLUMN gbf_news_item.kind IS
    '类型：character / weapon / summon / skin / portrait / form / uncap / balance / job / raid / quest / text / misc';
COMMENT ON COLUMN gbf_news_item.item_id IS '对应条目的 id；job / quest / text 等没有 id';
COMMENT ON COLUMN gbf_news_item.name_hint IS '页面里直接写出的名字（{{Item|…|n=名字}}）';
COMMENT ON COLUMN gbf_news_item.variant IS '变体标记，例如立绘 pos=81、形态 _st2';
