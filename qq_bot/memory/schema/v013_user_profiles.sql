-- v013：保留原对话及记忆，增加群消息结构化身份和联合画像的属性、证据、进度。
ALTER TABLE messages
    ADD COLUMN speaker_kind TEXT NOT NULL DEFAULT 'unknown'
        CHECK (speaker_kind IN ('human','bot','self','unknown')),
    ADD COLUMN mentions JSONB,
    ADD COLUMN reply_to TEXT,
    ADD COLUMN observed_at TIMESTAMPTZ;
UPDATE messages SET speaker_kind='self' WHERE role='assistant';
ALTER TABLE group_members
    ADD COLUMN speaker_kind TEXT NOT NULL DEFAULT 'unknown'
        CHECK (speaker_kind IN ('human','bot','self','unknown'));

CREATE TABLE user_profile_attributes (
    id BIGSERIAL PRIMARY KEY,
    user_id TEXT NOT NULL,
    group_id TEXT,
    category TEXT NOT NULL CHECK (category IN ('communication','interaction','interest','fact')),
    key TEXT NOT NULL,
    value JSONB NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('explicit','observed','legacy')),
    status TEXT NOT NULL CHECK (status IN ('candidate','active','inactive','superseded','withdrawn')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_evidence_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    supersedes_id BIGINT REFERENCES user_profile_attributes(id) ON DELETE SET NULL
);
CREATE UNIQUE INDEX ux_profile_active_key ON user_profile_attributes
    (user_id,group_id,key) NULLS NOT DISTINCT WHERE status='active';
CREATE INDEX ix_profile_scope ON user_profile_attributes (user_id,group_id,status);

CREATE TABLE user_profile_evidence (
    attribute_id BIGINT NOT NULL REFERENCES user_profile_attributes(id) ON DELETE CASCADE,
    message_id BIGINT NOT NULL,
    batch_id TEXT NOT NULL,
    polarity TEXT NOT NULL CHECK (polarity IN ('support','contradict')),
    source_kind TEXT NOT NULL CHECK (source_kind IN ('explicit','observed')),
    observed_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (attribute_id,message_id,polarity)
);

CREATE TABLE group_profile_progress (
    group_id TEXT PRIMARY KEY,
    profile_covers_to BIGINT NOT NULL DEFAULT 0,
    last_batch_id TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO group_profile_progress (group_id,profile_covers_to)
    SELECT group_id,max(covers_to) FROM group_summaries GROUP BY group_id;

COMMENT ON COLUMN messages.speaker_kind IS '已知人类、其他机器人、自身或未知的发言者类别';
COMMENT ON COLUMN messages.mentions IS '平台提供的被提及者 ID，self 表示本 Bot';
COMMENT ON COLUMN messages.reply_to IS '平台引用的消息 ID';
COMMENT ON COLUMN messages.observed_at IS '程序接收到消息的时间，旧数据回退到 created_at';
COMMENT ON COLUMN group_members.speaker_kind IS '程序已确认的成员类别';
COMMENT ON TABLE user_profile_attributes IS '原子化成员画像属性，群内观察与全局明确偏好按作用域保存';
COMMENT ON COLUMN user_profile_attributes.id IS '画像属性记录 ID';
COMMENT ON COLUMN user_profile_attributes.user_id IS '平台成员身份 ID';
COMMENT ON COLUMN user_profile_attributes.group_id IS '群内属性归属，NULL 为用户级属性';
COMMENT ON COLUMN user_profile_attributes.category IS '交流、互动、兴趣或事实';
COMMENT ON COLUMN user_profile_attributes.key IS '标准化属性键';
COMMENT ON COLUMN user_profile_attributes.value IS '属性值';
COMMENT ON COLUMN user_profile_attributes.origin IS '明确陈述、行为观察或旧个人记忆';
COMMENT ON COLUMN user_profile_attributes.status IS '候选、生效、停用、被替换或撤回';
COMMENT ON COLUMN user_profile_attributes.created_at IS '属性建立时间';
COMMENT ON COLUMN user_profile_attributes.last_evidence_at IS '最新有效原始消息的观察时间';
COMMENT ON COLUMN user_profile_attributes.updated_at IS '最近修改时间';
COMMENT ON COLUMN user_profile_attributes.supersedes_id IS '被新属性替换的旧记录';
COMMENT ON TABLE user_profile_evidence IS '画像属性的去重证据记录，保存引用而非聊天原文';
COMMENT ON COLUMN user_profile_evidence.attribute_id IS '对应的属性记录';
COMMENT ON COLUMN user_profile_evidence.message_id IS '源消息内部 ID，原文过期后保留引用';
COMMENT ON COLUMN user_profile_evidence.batch_id IS '摘要批次或回复直接声明的标识';
COMMENT ON COLUMN user_profile_evidence.polarity IS '支持或反例';
COMMENT ON COLUMN user_profile_evidence.source_kind IS '明确陈述或观察';
COMMENT ON COLUMN user_profile_evidence.observed_at IS '原始消息的观察时间';
COMMENT ON TABLE group_profile_progress IS '群画像已经处理的消息上界';
COMMENT ON COLUMN group_profile_progress.group_id IS '群 ID';
COMMENT ON COLUMN group_profile_progress.profile_covers_to IS '已处理的最大消息 ID';
COMMENT ON COLUMN group_profile_progress.last_batch_id IS '最近成功的联合摘要批次';
COMMENT ON COLUMN group_profile_progress.updated_at IS '最近推进时间';
