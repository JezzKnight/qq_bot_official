-- v016：/pc 的归属从设备移到绑定表，一台电脑可以有多个绑定身份。
-- 不迁移旧数据：原有的电脑和任务全部清空，需重新登记和绑定。
-- 配对码和待确认的绑定只放内存，不建表。

DROP TABLE pc_jobs;
DROP TABLE pc_devices;

CREATE TABLE pc_devices (
    id           BIGSERIAL PRIMARY KEY,
    name         TEXT NOT NULL,
    token_hash   TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ
);

CREATE TABLE pc_bindings (
    id           BIGSERIAL PRIMARY KEY,
    device_id    BIGINT NOT NULL REFERENCES pc_devices(id) ON DELETE CASCADE,
    bot_id       TEXT NOT NULL,
    group_openid TEXT NOT NULL DEFAULT '',
    openid       TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX ux_pc_bindings_device_identity
    ON pc_bindings (device_id, bot_id, group_openid, openid);
CREATE INDEX ix_pc_bindings_identity
    ON pc_bindings (bot_id, group_openid, openid);

CREATE TABLE pc_jobs (
    id            TEXT PRIMARY KEY,
    device_id     BIGINT NOT NULL REFERENCES pc_devices(id) ON DELETE CASCADE,
    binding_id    BIGINT NOT NULL REFERENCES pc_bindings(id) ON DELETE CASCADE,
    program       TEXT NOT NULL,
    title         TEXT NOT NULL,
    action        TEXT NOT NULL,
    params        JSONB NOT NULL DEFAULT '{}'::jsonb,
    state         TEXT NOT NULL,
    detail        TEXT NOT NULL DEFAULT '',
    summary       TEXT NOT NULL DEFAULT '',
    seq           INT NOT NULL DEFAULT 0,
    origin_msg_id TEXT NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at   TIMESTAMPTZ,
    notify_state  TEXT NOT NULL DEFAULT 'none'
);

CREATE INDEX ix_pc_jobs_device_created ON pc_jobs (device_id, created_at DESC);

COMMENT ON TABLE pc_devices IS '登记过的电脑；归属见 pc_bindings';
COMMENT ON COLUMN pc_devices.id IS '设备编号';
COMMENT ON COLUMN pc_devices.name IS '电脑名，同一绑定身份名下不区分大小写唯一';
COMMENT ON COLUMN pc_devices.token_hash IS '设备令牌的 sha256，不存明文';
COMMENT ON COLUMN pc_devices.created_at IS '登记时间';
COMMENT ON COLUMN pc_devices.last_seen_at IS '最后在线时间';

COMMENT ON TABLE pc_bindings IS '电脑与 QQ 身份的绑定';
COMMENT ON COLUMN pc_bindings.id IS '绑定编号';
COMMENT ON COLUMN pc_bindings.device_id IS '被绑定的电脑';
COMMENT ON COLUMN pc_bindings.bot_id IS '绑定时使用的机器人';
COMMENT ON COLUMN pc_bindings.group_openid IS '绑定所在的群，空串表示私聊';
COMMENT ON COLUMN pc_bindings.openid IS '私聊为 user_openid，群聊为 member_openid';
COMMENT ON COLUMN pc_bindings.created_at IS '绑定时间';

COMMENT ON TABLE pc_jobs IS '下发到电脑的任务及其最近状态';
COMMENT ON COLUMN pc_jobs.id IS '由机器人编号和 QQ 消息 id 推出的任务号，用于去重';
COMMENT ON COLUMN pc_jobs.device_id IS '执行任务的电脑';
COMMENT ON COLUMN pc_jobs.binding_id IS '发起任务的绑定，结果只发回它所在的会话';
COMMENT ON COLUMN pc_jobs.program IS '程序名';
COMMENT ON COLUMN pc_jobs.title IS '下发时的程序显示名，离线时展示用';
COMMENT ON COLUMN pc_jobs.action IS '动作名';
COMMENT ON COLUMN pc_jobs.params IS '校验后的动作参数';
COMMENT ON COLUMN pc_jobs.state IS '任务状态：pending、running 或各终态';
COMMENT ON COLUMN pc_jobs.detail IS '当前进度';
COMMENT ON COLUMN pc_jobs.summary IS '结束说明';
COMMENT ON COLUMN pc_jobs.seq IS '客户端上报序号，只接受更大的';
COMMENT ON COLUMN pc_jobs.origin_msg_id IS '触发任务的 QQ 消息 id，被动回复用';
COMMENT ON COLUMN pc_jobs.created_at IS '下发时间';
COMMENT ON COLUMN pc_jobs.updated_at IS '记录最近更新时间';
COMMENT ON COLUMN pc_jobs.finished_at IS '进入终态的时间';
COMMENT ON COLUMN pc_jobs.notify_state IS '结果投递状态：none、pending、sent 或 failed';
