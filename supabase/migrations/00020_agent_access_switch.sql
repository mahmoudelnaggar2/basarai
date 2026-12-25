-- Let each user turn off every agent they have connected.
-- The default keeps agents working for existing users.
--
-- profiles already has the row-level security and service_role grants this needs.

ALTER TABLE profiles
  ADD COLUMN agent_access_enabled BOOLEAN NOT NULL DEFAULT TRUE;

COMMENT ON COLUMN profiles.agent_access_enabled IS 'Whether the user''s agents may use Basar. Read on every agent request';
