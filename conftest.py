##Empty on purpose. Its presence puts the repo root on sys.path, so the tests
##can import monitor and broadlink_ac_mqtt under a bare "pytest" -- only
##"python -m pytest" adds the working directory by itself, and CI runs neither
##from inside tests/ nor with PYTHONPATH set.
