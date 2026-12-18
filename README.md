# CaptureMoments — AWS-Powered Photographer Booking System

A beginner-friendly Flask application for customers to discover photographers and request bookings, and for photographers to review and update booking requests.

## Features
- Customer and photographer registration and login.
- Password hashing, signed sessions, CSRF protection, role checks and server-side ownership checks.
- Photographer directory with specialties, city and indicative starting prices.
- Booking request creation, customer cancellation, and photographer confirmation/decline.
- AWS DynamoDB persistence in `AWS_MODE=aws`.
- Optional S3 portfolio image upload and optional SNS booking notification.
- Responsive HTML frontend; CSS and minimal JavaScript are embedded in each template.
- Local SQLite mode is provided only for development/testing. It is not used in AWS mode.

## Repository
`app.py` is the only Python application file. HTML pages are in `templates/`.

## Local run (development only)
Python 3.10+ recommended.

```bash
python -m venv .venv
# Windows PowerShell:
.venv\\Scripts\\Activate.ps1
# macOS/Linux:
source .venv/bin/activate
pip install -r requirements.txt
```

Set a secret key before running:
```powershell
# Windows PowerShell
$env:SECRET_KEY = "replace-with-a-long-random-secret"
$env:AWS_MODE = "local"
python app.py
```
```bash
# macOS/Linux
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export AWS_MODE=local
python app.py
```
Open http://127.0.0.1:5000. Local SQLite file `capturemoments_local.db` is created automatically. Three synthetic photographer profiles are inserted on first local run.

## AWS mode configuration
Set `AWS_MODE=aws`, `AWS_REGION`, `SECRET_KEY`, and table names. Attach an IAM role to the EC2 instance; do not place access keys in source code or `.env` on a public repository. Boto3 uses the instance profile automatically.

Create DynamoDB tables:
1. `CaptureMomentsUsers`: partition key `email` (String).
2. `CaptureMomentsPhotographers`: partition key `photographer_id` (String).
3. `CaptureMomentsBookings`: partition key `booking_id` (String), plus two global secondary indexes:
   - `user_email-created_at-index`: partition key `user_email` (String), sort key `created_at` (String).
   - `photographer_email-created_at-index`: partition key `photographer_email` (String), sort key `created_at` (String).

Use on-demand capacity for a student lab. Enable point-in-time recovery only if needed; it may add cost. Add tags `Project=CaptureMoments`.

Create an S3 bucket only if portfolio uploads are required. Keep Block Public Access enabled. Uploaded images are private; use a separate CloudFront/private delivery design before displaying them publicly. Set `S3_BUCKET` to the bucket name.

SNS is optional. Create a topic, set `SNS_TOPIC_ARN`, and grant `sns:Publish` on that exact topic ARN. Subscribe and confirm an email endpoint if email alerts are desired. The app treats SNS errors as non-fatal and does not claim email delivery merely because publish succeeds.

## IAM policy (replace account and bucket placeholders)
Attach an EC2 instance profile role with the following policy. Replace `<ACCOUNT_ID>` and `<BUCKET_NAME>`. Narrow permissions further for your lab if appropriate.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "CaptureMomentsDynamoDB",
      "Effect": "Allow",
      "Action": [
        "dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem",
        "dynamodb:Query", "dynamodb:Scan"
      ],
      "Resource": [
        "arn:aws:dynamodb:us-east-1:<ACCOUNT_ID>:table/CaptureMomentsUsers",
        "arn:aws:dynamodb:us-east-1:<ACCOUNT_ID>:table/CaptureMomentsPhotographers",
        "arn:aws:dynamodb:us-east-1:<ACCOUNT_ID>:table/CaptureMomentsBookings",
        "arn:aws:dynamodb:us-east-1:<ACCOUNT_ID>:table/CaptureMomentsBookings/index/*"
      ]
    },
    {
      "Sid": "CaptureMomentsS3Uploads",
      "Effect": "Allow",
      "Action": ["s3:PutObject"],
      "Resource": "arn:aws:s3:::<BUCKET_NAME>/portfolio/*"
    }
  ]
}
```
If SNS is enabled, add `sns:Publish` for the exact topic ARN. The EC2 role trust relationship must allow `ec2.amazonaws.com` to assume the role. Attach the role to the EC2 instance through an instance profile. No access keys are needed on the server.

## Deploy to EC2 (student lab)
1. Create an EC2 Ubuntu LTS instance in `us-east-1`, a small instance type suitable for your lab, 8–16 GiB storage, and a security group allowing SSH (22) only from your current IP. For a temporary HTTP lab, allow TCP 80 from your test IP; production should use HTTPS through a reverse proxy/load balancer.
2. Create/attach the IAM role above. Do not give the instance administrator permissions.
3. Connect by SSH. Install packages:
```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git
```
4. Clone your GitHub repository and enter it:
```bash
git clone https://github.com/YOUR-USERNAME/CaptureMoments.git
cd CaptureMoments
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```
5. Set environment variables in a root-owned file:
```bash
sudo install -m 600 /dev/null /etc/capturemoments.env
sudo nano /etc/capturemoments.env
```
Add `AWS_MODE=aws`, `AWS_REGION=us-east-1`, a strong `SECRET_KEY`, exact table names, and optional `S3_BUCKET` / `SNS_TOPIC_ARN`. Save and exit.
6. Create `/etc/systemd/system/capturemoments.service` (replace `/home/ubuntu/CaptureMoments` if your clone path differs):
```ini
[Unit]
Description=CaptureMoments Flask web app
After=network.target

[Service]
User=ubuntu
Group=ubuntu
WorkingDirectory=/home/ubuntu/CaptureMoments
EnvironmentFile=/etc/capturemoments.env
ExecStart=/home/ubuntu/CaptureMoments/.venv/bin/gunicorn --workers 2 --bind 127.0.0.1:8000 app:app
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```
7. Start and inspect:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now capturemoments
sudo systemctl status capturemoments
sudo journalctl -u capturemoments -f
```
8. Install and configure Nginx as a reverse proxy to `127.0.0.1:8000`; for production, configure a domain and HTTPS certificate. Do not expose port 8000 directly. For a quick isolated lab only, you may bind Gunicorn to `0.0.0.0:8000` and allow TCP 8000 from your own IP, then browse `http://EC2-PUBLIC-IP:8000`. This is HTTP testing only, not production.
9. After code updates: `git pull`, then `sudo systemctl restart capturemoments`.

## Six project milestones
1. **AWS infrastructure setup:** create the three DynamoDB tables and both booking GSIs exactly as listed; optionally create S3/SNS; create EC2 role and attach it. Verify with the DynamoDB console and EC2 role details.
2. **Source code and GitHub setup:** extract the ZIP, create a GitHub repository, upload `app.py`, `templates/`, `requirements.txt`, `.gitignore`, `.env.example`, and `README.md`. Never upload secrets or the local database.
3. **Cloud environment configuration:** SSH to EC2, install Python/Git, clone the repository, create a virtual environment, install requirements, and create the protected environment file.
4. **Application deployment and AWS integration:** configure the systemd service, start Gunicorn, inspect logs, and verify the site. Test a customer registration and confirm the user appears in DynamoDB.
5. **Functional workflows and testing:** register a customer and photographer, sign in as customer, submit a booking, sign in as photographer, confirm/decline it, and sign back in as customer to verify status. Test invalid forms and unauthorized routes. Test S3 only if enabled.
6. **Final verification and resource cleanup:** capture screenshots of homepage, registration, dashboards, DynamoDB items/indexes, S3 upload if enabled, and service status. When finished, back up needed data, then delete only resources tagged `Project=CaptureMoments`; remove EC2 before its security group/role dependencies, and delete storage only after confirming it contains no needed data.

## Test matrix
| Test | Expected result |
|---|---|
| Register valid customer | Account created; password stored as hash |
| Duplicate email | Registration rejected with safe message |
| Password shorter than 8 | Validation message |
| Login with valid credentials | Customer dashboard |
| Login with wrong password | Generic error |
| Customer opens photographer list | Profiles displayed |
| Customer books a future date | Booking saved as Pending |
| Customer books a past/invalid date | Rejected |
| Customer cancels own pending booking | Status becomes Cancelled |
| Customer tries photographer-only route | HTTP 403 |
| Photographer confirms own request | Status becomes Confirmed |
| Photographer attempts another photographer's booking | Denied |
| AWS credentials/permissions missing | Safe error and server log; no false success |
| S3 upload without bucket setting | Helpful warning |
| SNS publish error | Booking remains saved; failure logged |

## Troubleshooting
- `SECRET_KEY` missing: set it in the process environment or protected environment file.
- DynamoDB `AccessDeniedException`: check the EC2 role, table names, Region, and index ARNs.
- `ResourceNotFoundException`: verify table names, Region, and both GSIs have finished creating.
- `ValidationException` on query: check GSI names and key attribute names/types exactly.
- S3 upload denied: check bucket name, Region, role `s3:PutObject` permission, and bucket policy.
- Site does not start: `sudo journalctl -u capturemoments -n 100 --no-pager`; confirm the venv path and environment file.
- HTTP cannot connect: check EC2 security group, Nginx, service status, and public IP. Do not open SSH to the world.

## Scope and limitations
This is a student project starter, not a production marketplace. Pricing is indicative, there is no payment gateway, calendar conflict engine, chat, review system, or automated photographer verification. SNS email delivery requires a confirmed subscription and AWS account permissions. S3 uploads are private and the starter does not publish public image URLs. Local SQLite mode is for development only; deployed AWS mode uses DynamoDB. Costs depend on AWS Region, usage, storage, EC2 runtime, and data transfer; check the AWS Pricing Calculator and delete lab resources when finished.
