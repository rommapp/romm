-- CREATEDB lets the test user create the per-worker databases used under pytest-xdist.
SELECT 'CREATE ROLE romm_test LOGIN CREATEDB PASSWORD ''passwd'''
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'romm_test')\gexec
SELECT 'CREATE DATABASE romm_test OWNER romm_test'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'romm_test')\gexec
