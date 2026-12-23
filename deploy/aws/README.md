# Deploy Vera on AWS EC2 (beginner steps)

This guide creates one `t3.micro` EC2 instance, installs Docker, copies the project, builds the image, and starts Vera on port 8080.

## Before you start — read this

AWS Free Tier is **not a zero-cost guarantee**:

- AWS account signup normally requires a credit or debit card.
- EC2 `t3.micro` is free-tier eligible for a limited period, usually 12 months for a new account.
- Public IPv4 addresses, extra EBS storage, snapshots, data transfer and other services can create charges.
- If you leave the instance running after judging, it can cost money.

Set an AWS Budget alert before deploying. If you have no money, use the Cloudflare Tunnel or Render option in the root `DEPLOY.md` instead.

## 1. Create the AWS account

1. Open https://aws.amazon.com/ and create an account.
2. Verify your email and phone.
3. Add a payment method when AWS asks. This is required even for Free Tier.
4. Sign in to the AWS Console: https://console.aws.amazon.com/
5. In the top-right region selector, choose **Asia Pacific (Mumbai) ap-south-1** or another region close to you.

## 2. Set a billing alert

1. Open **Billing and Cost Management**.
2. Go to **Budgets**.
3. Create a monthly budget, for example **$1**.
4. Add an email alert at 80% and 100%.

This is your safety net. It does not stop resources automatically; it only emails you.

## 3. Create a limited IAM user

Do not use your root account access keys.

1. Open **IAM** → **Users** → **Create user**.
2. Name it `vera-deploy`.
3. Do **not** enable console access.
4. Choose **Attach policies directly** → **Create policy**.
5. Switch to the **JSON** tab and paste the contents of `deploy/aws/iam-policy.json`.
6. Name the policy `VeraEc2DeployPolicy` and create it.
7. Attach that policy to the `vera-deploy` user.

## 4. Create an access key

1. Open the `vera-deploy` user.
2. Go to **Security credentials**.
3. Choose **Create access key**.
4. Select **Application running outside AWS**.
5. Copy the **Access Key ID** and **Secret Access Key**.

Never paste these into chat, GitHub, or a file in this project.

## 5. Configure the AWS CLI

Open a new PowerShell window and run:

~~~powershell
aws configure --profile vera
~~~

Enter:

~~~text
AWS Access Key ID:     <paste your access key>
AWS Secret Access Key: <paste your secret key>
Default region name:   ap-south-1
Default output format: json
~~~

Verify:

~~~powershell
aws sts get-caller-identity --profile vera
~~~

You should see your AWS account ID and the `vera-deploy` user.

## 6. Deploy

From the project folder:

~~~powershell
.\deploy\aws\deploy-ec2.ps1 -Profile vera
~~~

The script will:

- Check your AWS credentials.
- Ask for your team name, members and contact email.
- Create a security group for ports 22 and 8080.
- Create an SSH key pair and save `deploy/aws/vera-ec2-key.pem`.
- Launch one `t3.micro` Amazon Linux 2023 instance.
- Wait for SSH.
- Package the project, copy it to EC2, and build the Docker image.
- Start the container with `--restart unless-stopped`.
- Print a public URL such as:

~~~text
http://203.0.113.10:8080
~~~

Verify from your browser:

~~~text
http://YOUR_PUBLIC_IP:8080/v1/healthz
http://YOUR_PUBLIC_IP:8080/v1/metadata
http://YOUR_PUBLIC_IP:8080/chat
~~~

Use the base URL (`http://YOUR_PUBLIC_IP:8080`) when submitting.

## 7. If deployment fails

Show the container logs:

~~~powershell
ssh -i .\deploy\aws\vera-ec2-key.pem ec2-user@YOUR_PUBLIC_IP "sudo docker logs vera"
~~~

Check that the EC2 security group allows inbound TCP 8080 from `0.0.0.0/0`.

## 8. Destroy everything after judging

~~~powershell
.\deploy\aws\destroy-ec2.ps1 -Profile vera
~~~

This terminates the instance and deletes the security group and key pair. Check the AWS Console afterward to confirm there are no remaining EC2 instances or EBS volumes.

## Manual alternative

If the script fails, follow the manual EC2 steps in the root `DEPLOY.md`.
