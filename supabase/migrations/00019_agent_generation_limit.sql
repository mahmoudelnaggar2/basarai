-- Limit how many generations a user's agents can start in any 24 hours.
--
-- Usage is counted apart from generations, so deleting a generation or a brand
-- frees nothing. It goes with the user, like everything else they own.

CREATE TABLE agent_generation_usage (
  user_id UUID NOT NULL REFERENCES profiles(user_id) ON DELETE CASCADE,
  used_at TIMESTAMPTZ NOT NULL,
  PRIMARY KEY (user_id, used_at)
);

COMMENT ON TABLE agent_generation_usage IS 'One row for each generation an agent started in the last 24 hours';
COMMENT ON COLUMN agent_generation_usage.user_id IS 'The user whose agent started it';
COMMENT ON COLUMN agent_generation_usage.used_at IS 'When it was started';

-- No policies: only the backend's role, which bypasses RLS, may use this table.
ALTER TABLE agent_generation_usage ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_generation_usage FORCE ROW LEVEL SECURITY;

-- 00016 gives service_role every right on new tables. This one needs fewer.
REVOKE ALL ON public.agent_generation_usage FROM public, anon, authenticated, service_role;
GRANT SELECT, INSERT, DELETE ON public.agent_generation_usage TO service_role;


-- Create an agent's generation and count it, or do neither.
--
-- Returns NULL when the generation was created. At the limit it creates nothing
-- and returns the time from which the user's agents can start one again.
--
-- SECURITY INVOKER: service_role already has the rights this needs.
CREATE FUNCTION public.create_agent_generation(
  p_id UUID,
  p_brand_id UUID,
  p_prompt TEXT,
  p_provider public.provider_t,
  p_model TEXT,
  p_platform_preset public.platform_preset_t,
  p_width INT,
  p_height INT,
  p_logo_mode public.logo_mode_t,
  p_daily_limit INT
)
RETURNS TIMESTAMPTZ
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = ''
AS $$
DECLARE
  v_user_id UUID;
  v_now TIMESTAMPTZ;
  v_available_at TIMESTAMPTZ;
BEGIN
  IF p_daily_limit IS NULL OR p_daily_limit < 1 THEN
    RAISE EXCEPTION 'p_daily_limit must be at least 1';
  END IF;

  -- The brand's owner is the one who is counted, whichever brand it is. Locking
  -- their profile makes simultaneous calls for the same user take turns.
  SELECT profiles.user_id INTO v_user_id
  FROM public.brands
  JOIN public.profiles ON profiles.user_id = brands.owner_user_id
  WHERE brands.id = p_brand_id
  FOR NO KEY UPDATE OF profiles;

  IF v_user_id IS NULL THEN
    RAISE EXCEPTION 'brand not found';
  END IF;

  -- Not NOW(), which is when this call began, before it waited for its turn.
  v_now := clock_timestamp();

  -- The limit is reached while the user's Nth latest use is under a day old,
  -- and ends when that use is a day old.
  SELECT used_at + INTERVAL '24 hours' INTO v_available_at
  FROM public.agent_generation_usage
  WHERE user_id = v_user_id
  ORDER BY used_at DESC
  OFFSET p_daily_limit - 1
  LIMIT 1;

  IF v_available_at > v_now THEN
    RETURN v_available_at;
  END IF;

  INSERT INTO public.generations (
    id, brand_id, prompt, provider, model, platform_preset, width, height, logo_mode, origin
  ) VALUES (
    p_id, p_brand_id, p_prompt, p_provider, p_model, p_platform_preset, p_width, p_height,
    p_logo_mode, 'agent'
  );

  DELETE FROM public.agent_generation_usage
  WHERE user_id = v_user_id AND used_at <= v_now - INTERVAL '24 hours';

  INSERT INTO public.agent_generation_usage (user_id, used_at) VALUES (v_user_id, v_now);

  RETURN NULL;
END;
$$;

REVOKE EXECUTE ON FUNCTION public.create_agent_generation FROM public, anon, authenticated;
GRANT EXECUTE ON FUNCTION public.create_agent_generation TO service_role;
