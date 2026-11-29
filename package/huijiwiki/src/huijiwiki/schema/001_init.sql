-- 001 · 初始表结构（角色 / 能力 / 武器 / 召唤石 / 数据集）
-- 由 huijiwiki 包自行管理，不参与主库 qq_bot 的 schema_version。

CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS gbf_dataset (
    key          TEXT PRIMARY KEY,
    data_version TEXT NOT NULL,
    records      INT NOT NULL,
    built_at     TEXT,
    loaded_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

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

CREATE INDEX IF NOT EXISTS idx_gbf_character_search_trgm
    ON gbf_character USING gin (search_text gin_trgm_ops);

CREATE TABLE IF NOT EXISTS gbf_ability (
    ability_id      BIGSERIAL PRIMARY KEY,
    character_id    BIGINT NOT NULL
        REFERENCES gbf_character(character_id) ON DELETE CASCADE,
    kind            TEXT NOT NULL,
    sort            INT NOT NULL,
    variant         TEXT NOT NULL DEFAULT '',
    name_chs        TEXT NOT NULL DEFAULT '',
    name_jp         TEXT NOT NULL DEFAULT '',
    icon_file       TEXT NOT NULL DEFAULT '',
    icon_url        TEXT NOT NULL DEFAULT '',
    cooldown        TEXT NOT NULL DEFAULT '',
    cooldown_levels JSONB NOT NULL DEFAULT '[]'::jsonb,
    description     TEXT NOT NULL DEFAULT '',
    segments        JSONB NOT NULL DEFAULT '[]'::jsonb,
    statuses        JSONB NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE (character_id, kind, sort)
);

CREATE INDEX IF NOT EXISTS idx_gbf_ability_character
    ON gbf_ability (character_id);
CREATE INDEX IF NOT EXISTS idx_gbf_ability_name_trgm
    ON gbf_ability USING gin ((name_chs || ' ' || name_jp) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_gbf_ability_desc_trgm
    ON gbf_ability USING gin (description gin_trgm_ops);

CREATE TABLE IF NOT EXISTS gbf_weapon (
    weapon_id    BIGINT PRIMARY KEY,
    name         TEXT NOT NULL,
    name_jp      TEXT NOT NULL DEFAULT '',
    name_en      TEXT NOT NULL DEFAULT '',
    series_name  TEXT NOT NULL DEFAULT '',
    element      TEXT NOT NULL DEFAULT '',
    kind         TEXT NOT NULL DEFAULT '',
    rarity       TEXT NOT NULL DEFAULT '',
    category     TEXT NOT NULL DEFAULT '',
    max_hp       TEXT NOT NULL DEFAULT '',
    max_atk      TEXT NOT NULL DEFAULT '',
    evo4_hp      TEXT NOT NULL DEFAULT '',
    evo4_atk     TEXT NOT NULL DEFAULT '',
    evo5_hp      TEXT NOT NULL DEFAULT '',
    evo5_atk     TEXT NOT NULL DEFAULT '',
    aliases      JSONB NOT NULL DEFAULT '[]'::jsonb,
    skill_names  JSONB NOT NULL DEFAULT '[]'::jsonb,
    search_text  TEXT NOT NULL DEFAULT '',
    data         JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_gbf_weapon_search_trgm
    ON gbf_weapon USING gin (search_text gin_trgm_ops);

CREATE TABLE IF NOT EXISTS gbf_summon (
    summon_id   BIGINT PRIMARY KEY,
    name        TEXT NOT NULL,
    name_jp     TEXT NOT NULL DEFAULT '',
    name_en     TEXT NOT NULL DEFAULT '',
    element     TEXT NOT NULL DEFAULT '',
    rarity      TEXT NOT NULL DEFAULT '',
    category    TEXT NOT NULL DEFAULT '',
    cv          TEXT NOT NULL DEFAULT '',
    max_hp      TEXT NOT NULL DEFAULT '',
    max_atk     TEXT NOT NULL DEFAULT '',
    aliases     JSONB NOT NULL DEFAULT '[]'::jsonb,
    search_text TEXT NOT NULL DEFAULT '',
    data        JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_gbf_summon_search_trgm
    ON gbf_summon USING gin (search_text gin_trgm_ops);

COMMENT ON TABLE gbf_dataset IS '最近一次灌入的产物版本';
COMMENT ON COLUMN gbf_dataset.key IS '固定为 gbf';
COMMENT ON COLUMN gbf_dataset.data_version IS '产物版本号（build 目录名）';
COMMENT ON COLUMN gbf_dataset.records IS '灌入的角色数';
COMMENT ON COLUMN gbf_dataset.built_at IS '产物构建时间';
COMMENT ON COLUMN gbf_dataset.loaded_at IS '灌入时间';

COMMENT ON TABLE gbf_character IS 'GBF 角色（可查询物化视图，真相是版本化产物）';
COMMENT ON COLUMN gbf_character.character_id IS '灰机 wiki 的角色 id';
COMMENT ON COLUMN gbf_character.name IS '中文名';
COMMENT ON COLUMN gbf_character.name_jp IS '日文名';
COMMENT ON COLUMN gbf_character.name_en IS '英文名';
COMMENT ON COLUMN gbf_character.title_jp IS '日文头衔';
COMMENT ON COLUMN gbf_character.aliases IS '玩家常用别名数组';
COMMENT ON COLUMN gbf_character.search_text IS '检索文本（中/日/英名+声优+别名）';
COMMENT ON COLUMN gbf_character.cv IS '声优';
COMMENT ON COLUMN gbf_character.rarity IS '稀有度（SSR/SR/R）';
COMMENT ON COLUMN gbf_character.element IS '属性';
COMMENT ON COLUMN gbf_character.type IS '类型';
COMMENT ON COLUMN gbf_character.race IS '种族';
COMMENT ON COLUMN gbf_character.gender IS '性别';
COMMENT ON COLUMN gbf_character.weapon IS '得意武器';
COMMENT ON COLUMN gbf_character.max_hp IS '初始最大 HP';
COMMENT ON COLUMN gbf_character.max_atk IS '初始最大攻击力';
COMMENT ON COLUMN gbf_character.flb_hp IS '满破 HP';
COMMENT ON COLUMN gbf_character.flb_atk IS '满破攻击力';
COMMENT ON COLUMN gbf_character.release_date IS '实装日期';
COMMENT ON COLUMN gbf_character.page IS '角色页标题（Char/{id}）';
COMMENT ON COLUMN gbf_character.ability_revid IS '角色页 revid；0 表示还没抓技能';
COMMENT ON COLUMN gbf_character.updated_at IS '最后一次灌入该行的时间';

COMMENT ON TABLE gbf_ability IS '角色奥义 / 技能 / 被动';
COMMENT ON COLUMN gbf_ability.ability_id IS '自增主键';
COMMENT ON COLUMN gbf_ability.character_id IS '所属角色';
COMMENT ON COLUMN gbf_ability.kind IS 'ougi 奥义 / skill 技能 / passive 被动';
COMMENT ON COLUMN gbf_ability.sort IS '页面内的展示顺序';
COMMENT ON COLUMN gbf_ability.variant IS '变体（同名技能的强化版等）';
COMMENT ON COLUMN gbf_ability.name_chs IS '中文名（可能为空，只剩日文名）';
COMMENT ON COLUMN gbf_ability.name_jp IS '日文名';
COMMENT ON COLUMN gbf_ability.icon_file IS '技能图标文件名';
COMMENT ON COLUMN gbf_ability.icon_url IS '技能图标原图地址';
COMMENT ON COLUMN gbf_ability.cooldown IS '使用间隔（原文，如「7回合」）';
COMMENT ON COLUMN gbf_ability.cooldown_levels IS '按等级变化的冷却，[{label, value}]';
COMMENT ON COLUMN gbf_ability.description IS '效果描述纯文本（表格已压平）';
COMMENT ON COLUMN gbf_ability.segments IS '保序片段（正文/换行/状态图标）';
COMMENT ON COLUMN gbf_ability.statuses IS '描述里引用的状态效果 [{tag, name, icon}]';

COMMENT ON TABLE gbf_weapon IS 'GBF 武器（可查询物化视图，完整字段在 data 列）';
COMMENT ON COLUMN gbf_weapon.weapon_id IS '灰机 wiki 的武器 id';
COMMENT ON COLUMN gbf_weapon.name IS '中文名';
COMMENT ON COLUMN gbf_weapon.name_jp IS '日文名';
COMMENT ON COLUMN gbf_weapon.name_en IS '英文名';
COMMENT ON COLUMN gbf_weapon.series_name IS '系列名';
COMMENT ON COLUMN gbf_weapon.element IS '属性';
COMMENT ON COLUMN gbf_weapon.kind IS '武器种类编号';
COMMENT ON COLUMN gbf_weapon.rarity IS '稀有度（SSR/SR/R）';
COMMENT ON COLUMN gbf_weapon.category IS '分类';
COMMENT ON COLUMN gbf_weapon.max_hp IS '满破前最大 HP';
COMMENT ON COLUMN gbf_weapon.max_atk IS '满破前最大攻击力';
COMMENT ON COLUMN gbf_weapon.evo4_hp IS '四突 HP';
COMMENT ON COLUMN gbf_weapon.evo4_atk IS '四突攻击力';
COMMENT ON COLUMN gbf_weapon.evo5_hp IS '五突 HP';
COMMENT ON COLUMN gbf_weapon.evo5_atk IS '五突攻击力';
COMMENT ON COLUMN gbf_weapon.aliases IS '玩家常用别名数组';
COMMENT ON COLUMN gbf_weapon.skill_names IS '技能名数组（对应 sk_name 字段）';
COMMENT ON COLUMN gbf_weapon.search_text IS '检索文本（中/日/英名+系列名+别名）';
COMMENT ON COLUMN gbf_weapon.data IS '原始记录 JSON（含技能图标等未单列字段）';
COMMENT ON COLUMN gbf_weapon.updated_at IS '最后一次灌入该行的时间';

COMMENT ON TABLE gbf_summon IS 'GBF 召唤石（可查询物化视图，完整字段在 data 列）';
COMMENT ON COLUMN gbf_summon.summon_id IS '灰机 wiki 的召唤石 id';
COMMENT ON COLUMN gbf_summon.name IS '中文名';
COMMENT ON COLUMN gbf_summon.name_jp IS '日文名';
COMMENT ON COLUMN gbf_summon.name_en IS '英文名';
COMMENT ON COLUMN gbf_summon.element IS '属性';
COMMENT ON COLUMN gbf_summon.rarity IS '稀有度（SSR/SR/R）';
COMMENT ON COLUMN gbf_summon.category IS '分类';
COMMENT ON COLUMN gbf_summon.cv IS '声优';
COMMENT ON COLUMN gbf_summon.max_hp IS '满破前最大 HP';
COMMENT ON COLUMN gbf_summon.max_atk IS '满破前最大攻击力';
COMMENT ON COLUMN gbf_summon.aliases IS '玩家常用别名数组';
COMMENT ON COLUMN gbf_summon.search_text IS '检索文本（中/日/英名+别名）';
COMMENT ON COLUMN gbf_summon.data IS '原始记录 JSON（含召唤效果、突破数值等）';
COMMENT ON COLUMN gbf_summon.updated_at IS '最后一次灌入该行的时间';
