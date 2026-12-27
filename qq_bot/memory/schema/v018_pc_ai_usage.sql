-- v018：AI 任务的执行时长、归一用量与服务端冻结估价。

ALTER TABLE pc_jobs ADD COLUMN is_ai BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE pc_jobs ADD COLUMN duration_ms BIGINT;
ALTER TABLE pc_jobs ADD COLUMN usage JSONB;
ALTER TABLE pc_jobs ADD COLUMN estimated_cost_cny NUMERIC(24, 10);
ALTER TABLE pc_jobs ADD COLUMN pricing_snapshot JSONB;

COMMENT ON COLUMN pc_jobs.is_ai IS '服务端下发时动作是否声明 prompt 能力';
COMMENT ON COLUMN pc_jobs.duration_ms IS '客户端上报的执行时长，未知为空';
COMMENT ON COLUMN pc_jobs.usage IS '校验归一后的用量快照，普通任务为空';
COMMENT ON COLUMN pc_jobs.estimated_cost_cny IS '终态冻结的人民币预估，空为未知';
COMMENT ON COLUMN pc_jobs.pricing_snapshot IS '冻结估价的状态、费率和缺失原因';
