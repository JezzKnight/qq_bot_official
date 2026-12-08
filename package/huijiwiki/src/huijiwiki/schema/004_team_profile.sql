-- 配队画像：roles（定位）与 tags（能力标签），由技能文本抽取得到
ALTER TABLE gbf_character
    ADD COLUMN IF NOT EXISTS roles text[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS tags text[] NOT NULL DEFAULT '{}',
    ADD COLUMN IF NOT EXISTS tag_counts jsonb NOT NULL DEFAULT '{}'::jsonb;

COMMENT ON COLUMN gbf_character.roles IS '配队定位：输出/辅助/坦克/治疗/弱体（可多选）';
COMMENT ON COLUMN gbf_character.tags IS '能力标签：追击/奥义加速/驱散/预防盾 等，供配队打分';
COMMENT ON COLUMN gbf_character.tag_counts IS '标签 → 命中次数，衡量该角色在这项能力上的密度';

CREATE INDEX IF NOT EXISTS gbf_character_tags_idx ON gbf_character USING GIN (tags);
CREATE INDEX IF NOT EXISTS gbf_character_roles_idx ON gbf_character USING GIN (roles);
