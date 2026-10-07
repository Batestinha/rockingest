-- Each save can retry a failed check without retrying it on every browser poll.
ALTER TABLE agent_connection_tests ADD COLUMN request_id uuid;
CREATE INDEX agent_configuration_check_request ON agent_connection_tests(
  connection_id,request_id,connection_revision,created_at DESC);
