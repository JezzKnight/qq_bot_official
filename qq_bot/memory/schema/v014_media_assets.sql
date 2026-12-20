-- v014：耐久媒体资产、消息附件映射与表情包来源。
-- 同一 SHA-256 内容只登记一次；消息附件关系只保存首次映射。
-- 分析结果版本与摘要处理版本分开记录，失败和 pending 状态对摘要可见。

ALTER TABLE stickers
    ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'
        CHECK (source IN ('manual', 'collected'));

COMMENT ON COLUMN stickers.source IS '表情包来源：manual 为人工维护，collected 为媒体分析自动收集';

CREATE TABLE media_assets (
    sha256           TEXT PRIMARY KEY,
    path             TEXT NOT NULL,
    mime             TEXT,
    width            INT,
    height           INT,
    frame_count      INT,
    duration_ms      INT,
    analysis         JSONB NOT NULL DEFAULT '{}'::jsonb,
    status           TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
    analysis_version INT NOT NULL DEFAULT 0 CHECK (analysis_version >= 0),
    attempts         INT NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    lease_until      TIMESTAMPTZ,
    claim_id         TEXT,
    retry_at         TIMESTAMPTZ,
    error            TEXT,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX ix_media_assets_due
    ON media_assets (status, retry_at, lease_until, attempts);

CREATE TABLE message_media (
    message_id               BIGINT NOT NULL
        REFERENCES messages(id) ON DELETE CASCADE,
    attachment_index         INT NOT NULL CHECK (attachment_index >= 0),
    asset_sha256             TEXT NOT NULL
        REFERENCES media_assets(sha256) ON DELETE CASCADE,
    summary_processed_version INT NOT NULL DEFAULT 0
        CHECK (summary_processed_version >= 0),
    PRIMARY KEY (message_id, attachment_index)
);

CREATE INDEX ix_message_media_asset ON message_media (asset_sha256);

COMMENT ON TABLE media_assets IS '按 SHA-256 去重的耐久媒体资产及分析处理状态';
COMMENT ON COLUMN media_assets.sha256 IS '媒体文件内容 SHA-256，作为跨消息唯一标识';
COMMENT ON COLUMN media_assets.path IS '媒体文件相对持久目录的路径';
COMMENT ON COLUMN media_assets.mime IS '分析确认的 MIME 类型，处理完成前可为空';
COMMENT ON COLUMN media_assets.width IS '图像或动画宽度像素数，处理完成前可为空';
COMMENT ON COLUMN media_assets.height IS '图像或动画高度像素数，处理完成前可为空';
COMMENT ON COLUMN media_assets.frame_count IS '图像帧数，静态图为 1，处理完成前可为空';
COMMENT ON COLUMN media_assets.duration_ms IS '动画时长毫秒数，静态图可空';
COMMENT ON COLUMN media_assets.analysis IS '结构化视觉分析结果，完整版本由分析版本标识';
COMMENT ON COLUMN media_assets.status IS '分析状态：pending、processing、completed 或 failed';
COMMENT ON COLUMN media_assets.analysis_version IS '已完成分析结果的版本号，未分析时为 0';
COMMENT ON COLUMN media_assets.attempts IS '已领取的分析尝试次数，上限为 3';
COMMENT ON COLUMN media_assets.lease_until IS '处理中任务的租约到期时间，过期后可重新领取';
COMMENT ON COLUMN media_assets.claim_id IS '当前处理者持有的随机领取标识，用于完成或失败所有权校验';
COMMENT ON COLUMN media_assets.retry_at IS '下次允许重试的时间，空表示立即可领取';
COMMENT ON COLUMN media_assets.error IS '最近一次分析失败的错误说明';
COMMENT ON COLUMN media_assets.created_at IS '资产首次登记时间';
COMMENT ON COLUMN media_assets.updated_at IS '资产记录最近更新时间';

COMMENT ON TABLE message_media IS '消息附件与媒体资产的不可覆盖映射及摘要处理进度';
COMMENT ON COLUMN message_media.message_id IS '包含该附件的消息内部 ID';
COMMENT ON COLUMN message_media.attachment_index IS '消息内附件的顺序索引，从 0 开始';
COMMENT ON COLUMN message_media.asset_sha256 IS '附件指向的媒体资产 SHA-256';
COMMENT ON COLUMN message_media.summary_processed_version IS '摘要已处理到的资产分析版本号';
