import re

# An experimentID becomes part of a path, so only accept what is safe there
EXPERIMENT_ID = re.compile(r'[A-Za-z0-9_-]{1,64}')
