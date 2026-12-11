-- Grant the backend's role access to the app tables.
--
-- The backend talks to Postgres only as service_role (SUPABASE_SECRET_KEY);
-- auth is Clerk, so anon/authenticated get nothing. Earlier migrations relied
-- on Supabase's old default privileges to grant these tables to service_role.
-- Newer Supabase projects no longer grant new public tables automatically,
-- which left every request failing with "permission denied for table
-- profiles" (42501). Only the explicitly granted views and vault functions
-- worked.

GRANT SELECT, INSERT, UPDATE, DELETE
  ON public.profiles,
     public.brands,
     public.brand_kits,
     public.provider_keys,
     public.generations
  TO service_role;

-- Tables created by later migrations (run as postgres) get the same grant.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO service_role;
