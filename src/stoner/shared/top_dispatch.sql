-- Shared by the native & Python inbox. The body and subject are never proof.
SELECT e.payload
  FROM message p JOIN event_log e ON e.ts=p.created_at
 WHERE p.id=?1 AND p.kind='event' AND p.sender='user' AND p.to_type='session'
   AND e.kind='top_message' AND e.source='web' AND json_valid(e.payload)
   AND json_extract(e.payload,'$.id')=p.id
   AND json_extract(e.payload,'$.dispatch.to')=p.to_value
   AND NOT EXISTS (SELECT 1 FROM message_guard g WHERE g.message_id=p.id)
   AND NOT EXISTS (SELECT 1 FROM message_unverified_sender u WHERE u.message_id=p.id)
