#!/usr/bin/env bash
set -euxo pipefail

dnf update -y
dnf install -y docker unzip tar
systemctl enable --now docker
usermod -aG docker ec2-user

mkdir -p /home/ec2-user/vera
chown -R ec2-user:ec2-user /home/ec2-user/vera

echo "EC2 bootstrap complete. Docker is ready."
