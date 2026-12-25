-- Add the presets the app offers that platform_preset_t was missing.
-- Without them, saving a generation with one of these presets fails.
-- IF NOT EXISTS makes this safe to run where a value is already there.

ALTER TYPE platform_preset_t ADD VALUE IF NOT EXISTS 'instagram_reel_cover';
ALTER TYPE platform_preset_t ADD VALUE IF NOT EXISTS 'facebook_cover';
ALTER TYPE platform_preset_t ADD VALUE IF NOT EXISTS 'tiktok_video_cover';
