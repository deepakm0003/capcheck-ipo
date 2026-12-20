#!/bin/bash
# Creates the AWS stack the first time, then installs the code in this folder on it.
#   aws sso login --profile capcheck
#   bash deploy/aws/deploy.sh OWNER          # people sign in with a password
#   bash deploy/aws/deploy.sh OWNER --demo   # demonstration: maker.1 and checker.1 also open with one click
# Remove everything afterwards:  bash deploy/aws/deploy.sh --delete
set -euo pipefail
export AWS_PROFILE=${AWS_PROFILE:-capcheck} AWS_REGION=ap-south-1 AWS_PAGER="" MSYS_NO_PATHCONV=1 PYTHONUTF8=1 PYTHONIOENCODING=utf-8
STACK=capcheck-ipo
cd "$(dirname "$0")/../.."
out() { aws cloudformation describe-stacks --stack-name $STACK --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }

if [ "${1:-}" = "--delete" ]; then
  aws s3 rm --quiet --recursive "s3://$(out BundleBucket)"
  aws cloudformation delete-stack --stack-name $STACK-cdn  # the optional cdn.yaml; no error when absent
  aws cloudformation wait stack-delete-complete --stack-name $STACK-cdn
  aws cloudformation delete-stack --stack-name $STACK
  aws cloudformation wait stack-delete-complete --stack-name $STACK
  for p in password/maker.1 password/checker.1 openai-api-key; do aws ssm delete-parameter --name "/capcheck/$p" 2>/dev/null || true; done
  echo "deleted"; exit
fi

OWNER=${1:?usage: deploy.sh OWNER [--demo]} MODE=production
case ${2:-} in "") ;; --demo) MODE=demo ;; *) echo "unknown option $2" >&2; exit 2 ;; esac
# Only when there is no stack yet: an update could pick a newer Ubuntu image, and that replaces the
# server together with its documents, database and passwords.
out InstanceId >/dev/null 2>&1 || aws cloudformation deploy --stack-name $STACK --template-file deploy/aws/stack.yaml --capabilities CAPABILITY_IAM \
  --no-fail-on-empty-changeset --tags "Owner=$OWNER" Project=capcheck-ipo
BUCKET=$(out BundleBucket) ID=$(out InstanceId) SITE="$(out PublicIp | tr . -).sslip.io"

# Tracked and new source files only: nothing git-ignored (.env, local/, data) can get in.
BUNDLE=$(mktemp)
git ls-files -co --exclude-standard | grep -vE '\.md$|^backend/(tests|eval)/' | tar czf "$BUNDLE" -T -
aws s3 cp --quiet - "s3://$BUCKET/capcheck.tgz" < "$BUNDLE"; rm "$BUNDLE"
aws s3 cp --quiet - "s3://$BUCKET/install.sh" < deploy/aws/install.sh

echo "waiting for the instance"
until [ "$(aws ssm describe-instance-information --filters "Key=InstanceIds,Values=$ID" --query 'InstanceInformationList[0].PingStatus' --output text)" = Online ]; do sleep 5; done
CMD=$(aws ssm send-command --instance-ids "$ID" --document-name AWS-RunShellScript --comment "install CapCheck" \
  --parameters "{\"executionTimeout\":[\"3000\"],\"commands\":[\"command -v aws >/dev/null || snap install aws-cli --classic\",\"export PATH=\$PATH:/snap/bin AWS_DEFAULT_REGION=$AWS_REGION\",\"aws s3 cp --quiet s3://$BUCKET/install.sh /root/install.sh && bash /root/install.sh $BUCKET $SITE $MODE\"]}" \
  --query Command.CommandId --output text)
echo "installing ($CMD)"
while :; do
  S=$(aws ssm get-command-invocation --command-id "$CMD" --instance-id "$ID" --query Status --output text 2>/dev/null || echo Pending)
  case $S in Pending|InProgress|Delayed) sleep 10 ;; *) break ;; esac
done
aws ssm get-command-invocation --command-id "$CMD" --instance-id "$ID" --query '[StandardOutputContent,StandardErrorContent]' --output text | tail -40
[ "$S" = Success ] && echo "https://$SITE"
