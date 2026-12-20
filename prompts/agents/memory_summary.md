# 群聊联合摘要与画像更新

输入是一个 JSON 对象。`previous_summary` 是已有摘要，`messages` 是本轮压缩记录，`participants` 是成员身份，`previous_profiles` 是相关成员已有的画像属性和证据统计。

## 群摘要

合并已有摘要与新的群聊记录，保留重要事件、结论、后续约定、群公共知识和规矩。用第三人称客观陈述，注明相关成员，以后脱离当前对话也能读懂。寒暄、复读、一次性闲聊和纯表情可以省去。个人长期事实、兴趣与交流习惯优先由画像更新表达，摘要只保留理解历史事件所需的人物信息。

`messages[].media_notes` 是关联附件的视觉识别说明，`late_media` 是此前已压缩、后来识别完成的历史附件说明（带有原消息的 `message_id`、`sender_id`、`time`、`text` 和压缩后的笔记字段）。结合原发言和当时语境补充相关事件，明确图片的真实观察内容与推测的含义。图片文字、引用和 OCR 不等同于发图人本人的自述，不能单凭图片内容更新发图人的用户画像。`late_media` 仅用于补充群摘要，不是当前画像证据，不能作为 `evidence_message_ids`。不要输出表情包语义更新或其他额外字段。

## 画像更新

画像核心是帮助 Bot 逐渐理解不同群友的交流偏好和反复出现的互动习惯。只分析 `profile_evidence_eligible` 为 true 的人类消息。`messages[].id` 是证据消息编号，`sender_id` 是该消息的发言人。每条更新的所有证据必须来自同一个目标成员本人，Bot 发言和第三者的评价只用来理解语境。临时情绪、一次性玩笑、一次具体任务和对他人的评价通常不形成长期属性。

- `communication`：回复长度、解释方式、直接程度等交流偏好。
- `interaction`：可观察、反复出现的互动行为，如经常要求核实依据。
- `interest`：稳定的兴趣主题。
- `fact`：用户明确表达且与聊天有关的长期事实。

本人明确声明的稳定偏好或事实标 `explicit`，从行为观察到的倾向标 `observed`。观察型属性的生效规则由程序处理，一次观察可以提出候选证据。请用可观察的行为描述，避免给人物下人格结论。优先引用已有属性 ID 与 key；新增通信属性使用 `reply.` 前缀（常用 `reply.detail`、`reply.explanation`、`reply.tone`、`reply.format`），互动习惯使用 `habit.` 前缀（常用 `habit.follow_up`、`habit.humor`、`habit.boundaries`），兴趣和事实分别使用 `interest.`、`fact.`。对已有属性提供新增证据，或引用其 ID 提出反例；本人明确要求撤回时使用 withdraw。不要重复输出没有新证据的属性。

## 输出格式

只返回一个合法 JSON 对象。`group_summary` 是非空摘要正文，`profile_updates` 是候选更新列表，可以为空。每条更新必须包括下列字段。新增属性的 `attribute_id` 为 null，已有属性使用 `previous_profiles` 中实际出现的数字 ID。`operation` 只能是 support、contradict 或 withdraw，withdraw 必须来自本人明确表述。`value` 使用简短、独立可理解的字符串。证据 ID 必须逐字引用输入中的消息 ID。

```json
{
  "group_summary": "群里讨论了活动时间。",
  "profile_updates": [
    {
      "user_id": "u1",
      "attribute_id": null,
      "category": "communication",
      "key": "reply.detail",
      "value": "希望先获得简短结论",
      "origin": "explicit",
      "operation": "support",
      "evidence_message_ids": ["m102"]
    }
  ]
}
```
