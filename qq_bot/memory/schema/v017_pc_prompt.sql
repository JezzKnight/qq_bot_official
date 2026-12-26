-- v017：/pc ai 的任务结论、未核实标记，以及回答询问后用于被动回复的消息。

ALTER TABLE pc_jobs ADD COLUMN result TEXT NOT NULL DEFAULT '';
ALTER TABLE pc_jobs ADD COLUMN unverified BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE pc_jobs ADD COLUMN reply_msg_id TEXT NOT NULL DEFAULT '';
ALTER TABLE pc_jobs ADD COLUMN reply_at TIMESTAMPTZ;

COMMENT ON COLUMN pc_jobs.result IS '程序给出的完整结论，summary 只是开头';
COMMENT ON COLUMN pc_jobs.unverified IS '程序自称完成但没有核实过结果';
COMMENT ON COLUMN pc_jobs.reply_msg_id IS '发起人最近一次有效回答的消息 id，空则用 origin_msg_id';
COMMENT ON COLUMN pc_jobs.reply_at IS 'reply_msg_id 那条消息的记录时间';
