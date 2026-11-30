-- 新闻（更新记录）：News/YYYY/MMDD 页面解析出的「某一天更新了什么」。
--
-- 只存 id 与分节，不存名字：名字由查询方按 id 反查角色/武器/召唤石表，
-- 新条目在目录刷新前会查不到名字，查询时按「资料同步中」处理。

CREATE TABLE IF NOT EXISTS gbf_news_page (
    news_date date PRIMARY KEY,
    title text NOT NULL,
    fetched_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS gbf_news_item (
    news_date date NOT NULL
        REFERENCES gbf_news_page (news_date) ON DELETE CASCADE,
    section text NOT NULL,
    section_sort integer NOT NULL,
    sort integer NOT NULL,
    kind text NOT NULL,
    item_id bigint,
    count integer NOT NULL DEFAULT 1,
    label text NOT NULL DEFAULT '',
    PRIMARY KEY (news_date, section, sort)
);

CREATE INDEX IF NOT EXISTS idx_gbf_news_item_id
    ON gbf_news_item (kind, item_id);

COMMENT ON TABLE gbf_news_page IS 'GBF 更新记录：按日期一行，来源是 wiki 的 News/YYYY/MMDD 页面';
COMMENT ON COLUMN gbf_news_page.news_date IS '更新日期，例如 2026-11-30';
COMMENT ON COLUMN gbf_news_page.title IS '页面标题，例如 News/2026/1130';
COMMENT ON COLUMN gbf_news_page.fetched_at IS '抓取时间';

COMMENT ON TABLE gbf_news_item IS '更新记录里的条目：新角色 / 新武器 / 新召唤石 / 摹写技能等';
COMMENT ON COLUMN gbf_news_item.news_date IS '所属更新日期';
COMMENT ON COLUMN gbf_news_item.section IS '分节标题，例如 新角色、新武器、新摹写技能';
COMMENT ON COLUMN gbf_news_item.section_sort IS '分节在页面里的顺序';
COMMENT ON COLUMN gbf_news_item.sort IS '条目在本节内的顺序';
COMMENT ON COLUMN gbf_news_item.kind IS '类型：character / weapon / summon / misc';
COMMENT ON COLUMN gbf_news_item.item_id IS '角色 / 武器 / 召唤石的 id；misc 条目为空';
COMMENT ON COLUMN gbf_news_item.count IS '数量（没有 id 的条目按个数记，例如 3 个摹写技能）';
COMMENT ON COLUMN gbf_news_item.label IS '补充说明（misc 条目用）';
