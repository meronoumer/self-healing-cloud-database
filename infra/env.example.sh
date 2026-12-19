# Connection settings for the experiments.
#   cp infra/env.example.sh infra/env.sh   # then put in the real password
#   source infra/env.sh                    # in every new terminal
# infra/env.sh is in .gitignore so the real password never reaches GitHub.

# Part 1: the database VM (also the edge in Part 2), reached over libvirt's NAT network
export DATABASE_URL='host=192.168.122.92 port=5432 dbname=failure_lab user=lab password=CHANGE_ME'
export VM_NAME=pg-recovery-test

# Part 2: edge and cloud databases
export EDGE_URL='host=192.168.122.92 port=5432 dbname=failure_lab user=lab password=CHANGE_ME'
export CLOUD_URL='host=10.10.0.20 port=5432 dbname=failure_lab user=lab password=CHANGE_ME'
