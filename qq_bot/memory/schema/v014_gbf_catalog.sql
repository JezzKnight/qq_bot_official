-- GBF 角色目录：由 huijiwiki 包产出的 records.json 灌入。
--
-- 这里的表是「可查询的物化视图」，不是真相来源：真相是版本化产物
-- ``data/gbf/build/<版本>/records.json``。所以整表可以随时清空重建，
-- 不做逐字段 diff，也不在库里维护业务历史。
--
-- 检索用 pg_trgm：中文名、日文名、英文名、头衔、声优、别名都拼进
-- ``search_text``，一次 trigram 索引即可覆盖「莉莉 / リリィ / Lily」三种输入。

CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS gbf_dataset (
    key          TEXT PRIMARY KEY,
    data_version TEXT NOT NULL,
    records      INT NOT NULL,
    built_at     TEXT,
    loaded_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON TABLE gbf_dataset IS '最近一次灌入的产物版本（用于回答「数据是哪一版」）';

CREATE TABLE IF NOT EXISTS gbf_character (
    character_id  BIGINT PRIMARY KEY,
    name          TEXT NOT NULL,
    name_jp       TEXT NOT NULL DEFAULT '',
    name_en       TEXT NOT NULL DEFAULT '',
    title_jp      TEXT NOT NULL DEFAULT '',
    aliases       JSONB NOT NULL DEFAULT '[]'::jsonb,
    search_text   TEXT NOT NULL DEFAULT '',
    cv            TEXT NOT NULL DEFAULT '',
    rarity        TEXT NOT NULL DEFAULT '',
    element       TEXT NOT NULL DEFAULT '',
    type          TEXT NOT NULL DEFAULT '',
    race          TEXT NOT NULL DEFAULT '',
    gender        TEXT NOT NULL DEFAULT '',
    weapon        TEXT NOT NULL DEFAULT '',
    max_hp        TEXT NOT NULL DEFAULT '',
    max_atk       TEXT NOT NULL DEFAULT '',
    flb_hp        TEXT NOT NULL DEFAULT '',
    flb_atk       TEXT NOT NULL DEFAULT '',
    release_date  TEXT NOT NULL DEFAULT '',
    page          TEXT NOT NULL DEFAULT '',
    ability_revid BIGINT NOT NULL DEFAULT 0,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

COMMENT ON COLUMN gbf_character.ability_revid IS '角色页最近一次解析的 revid；0 表示还没抓过奥义/技能';

CREATE INDEX IF NOT EXISTS idx_gbf_character_search_trgm
    ON gbf_character USING gin (search_text gin_trgm_ops);

CREATE TABLE IF NOT EXISTS gbf_ability (
    ability_id     BIGSERIAL PRIMARY KEY,
    character_id   BIGINT NOT NULL
        REFERENCES gbf_character(character_id) ON DELETE CASCADE,
    kind           TEXT NOT NULL,
    sort           INT NOT NULL,
    variant        TEXT NOT NULL DEFAULT '',
    name_chs       TEXT NOT NULL DEFAULT '',
    name_jp        TEXT NOT NULL DEFAULT '',
    icon_file      TEXT NOT NULL DEFAULT '',
    icon_url       TEXT NOT NULL DEFAULT '',
    cooldown       TEXT NOT NULL DEFAULT '',
    cooldown_levels JSONB NOT NULL DEFAULT '[]'::jsonb,
    description    TEXT NOT NULL DEFAULT '',
    segments       JSONB NOT NULL DEFAULT '[]'::jsonb,
    statuses       JSONB NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE (character_id, kind, sort)
);

COMMENT ON COLUMN gbf_ability.segments IS '保序片段（正文/换行/内联状态图标），供渲染使用';

CREATE INDEX IF NOT EXISTS idx_gbf_ability_character
    ON gbf_ability (character_id);
CREATE INDEX IF NOT EXISTS idx_gbf_ability_name_trgm
    ON gbf_ability USING gin ((name_chs || ' ' || name_jp) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_gbf_ability_desc_trgm
    ON gbf_ability USING gin (description gin_trgm_ops);
