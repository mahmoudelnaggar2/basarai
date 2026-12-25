-- Record where each generation was asked for: the web app or an agent.
-- The default makes existing rows 'web', and keeps web inserts working
-- whether or not they name the column.

CREATE TYPE generation_origin_t AS ENUM ('web', 'agent');

ALTER TABLE generations
  ADD COLUMN origin generation_origin_t NOT NULL DEFAULT 'web';

COMMENT ON COLUMN generations.origin IS 'Where the generation was asked for (web or agent)';
