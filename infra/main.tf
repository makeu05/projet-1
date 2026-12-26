data "aws_caller_identity" "current" {}

data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
}

data "aws_ami" "ubuntu_24_04" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-amd64-server-*"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

# --- Stockage Objet S3 (chiffre AES256, acces public bloque) ---
resource "aws_s3_bucket" "videos" {
  bucket        = "${var.project_name}-videos-${data.aws_caller_identity.current.account_id}"
  force_destroy = true

  tags = {
    Project = var.project_name
    Role    = "cloud-media-store"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "videos" {
  bucket = aws_s3_bucket.videos.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "videos" {
  bucket                  = aws_s3_bucket.videos.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "videos" {
  bucket = aws_s3_bucket.videos.id

  rule {
    id     = "expire-old-clips"
    status = "Enabled"

    filter {}

    expiration {
      days = var.s3_retention_days
    }
  }
}

# --- Base NoSQL DynamoDB (metadonnees & dedup idempotente) ---
resource "aws_dynamodb_table" "metadata" {
  name         = "${var.project_name}-metadata"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "segment_id"

  attribute {
    name = "segment_id"
    type = "S"
  }

  server_side_encryption {
    enabled = true
  }

  tags = {
    Project = var.project_name
    Role    = "cloud-metadata-store"
  }
}

# --- Paire de cles SSH optionnelle geree par Terraform ---
resource "aws_key_pair" "deployer" {
  count      = var.ssh_public_key != "" ? 1 : 0
  key_name   = "${var.project_name}-deployer-key"
  public_key = var.ssh_public_key
}

# --- IAM Moindre Privilege optionnel pour EC2 (zero cle statique AWS) ---
resource "aws_iam_role" "cloud_ec2_role" {
  count = var.use_iam_role ? 1 : 0
  name  = "${var.project_name}-cloud-ec2-role"

  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Action = "sts:AssumeRole"
        Effect = "Allow"
        Principal = {
          Service = "ec2.amazonaws.com"
        }
      }
    ]
  })
}

resource "aws_iam_role_policy" "cloud_ec2_policy" {
  count = var.use_iam_role ? 1 : 0
  name  = "${var.project_name}-cloud-least-privilege"
  role  = aws_iam_role.cloud_ec2_role[0].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "S3BucketScopedAccess"
        Effect = "Allow"
        Action = [
          "s3:PutObject",
          "s3:GetObject",
          "s3:DeleteObject",
          "s3:ListBucket"
        ]
        Resource = [
          aws_s3_bucket.videos.arn,
          "${aws_s3_bucket.videos.arn}/*"
        ]
      },
      {
        Sid    = "DynamoDBScopedAccess"
        Effect = "Allow"
        Action = [
          "dynamodb:PutItem",
          "dynamodb:GetItem",
          "dynamodb:UpdateItem",
          "dynamodb:DeleteItem",
          "dynamodb:Scan",
          "dynamodb:Query",
          "dynamodb:DescribeTable"
        ]
        Resource = [
          aws_dynamodb_table.metadata.arn
        ]
      }
    ]
  })
}

resource "aws_iam_instance_profile" "cloud_ec2_profile" {
  count = var.use_iam_role ? 1 : 0
  name  = "${var.project_name}-cloud-profile"
  role  = aws_iam_role.cloud_ec2_role[0].name
}

# --- Security Group Cloud (SSH restreint + HTTP/HTTPS frontal Nginx) ---
resource "aws_security_group" "cloud_sg" {
  name        = "${var.project_name}-cloud-sg"
  description = "Acces SSH restreint et HTTP/HTTPS public vers Nginx"
  vpc_id      = data.aws_vpc.default.id

  ingress {
    description = "SSH operateur restreint"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = [var.allowed_ssh_cidr]
  }

  ingress {
    description = "HTTP Nginx (Viewer + API Ingestion)"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = [var.allowed_web_cidr != "" ? var.allowed_web_cidr : var.allowed_ssh_cidr]
  }

  ingress {
    description = "HTTPS Nginx (Viewer + API Ingestion)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = [var.allowed_web_cidr != "" ? var.allowed_web_cidr : var.allowed_ssh_cidr]
  }

  egress {
    description = "Sortie Internet (mises a jour & APIs AWS)"
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Project = var.project_name
  }
}

# --- Instance EC2 Cloud (t3.medium, IMDSv2 strict, disque gp3 chiffre, swap) ---
resource "aws_instance" "cloud_vm" {
  ami                         = data.aws_ami.ubuntu_24_04.id
  instance_type               = var.instance_type
  subnet_id                   = data.aws_subnets.default.ids[0]
  vpc_security_group_ids      = [aws_security_group.cloud_sg.id]
  iam_instance_profile        = var.use_iam_role ? aws_iam_instance_profile.cloud_ec2_profile[0].name : null
  key_name                    = var.ssh_public_key != "" ? aws_key_pair.deployer[0].key_name : (var.key_name != "" ? var.key_name : null)
  associate_public_ip_address = true

  user_data = <<-EOF
    #!/usr/bin/env bash
    set -euo pipefail
    if [ "${var.swap_size_mb}" -gt 0 ] && [ ! -f /swapfile ]; then
      fallocate -l "${var.swap_size_mb}M" /swapfile || dd if=/dev/zero of=/swapfile bs=1M count="${var.swap_size_mb}"
      chmod 600 /swapfile
      mkswap /swapfile
      swapon /swapfile
      grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    fi
  EOF

  user_data_replace_on_change = false

  metadata_options {
    http_endpoint = "enabled"
    http_tokens   = "required" # IMDSv2 strict
    http_put_response_hop_limit = 2          # requis depuis un conteneur
  }

  root_block_device {
    volume_size = 20
    volume_type = "gp3"
    encrypted   = true
  }

  tags = {
    Name    = "${var.project_name}-cloud-vm"
    Project = var.project_name
  }
}

# --- Generation automatique de l'inventaire Ansible Cloud ---
resource "local_file" "ansible_cloud_inventory" {
  filename        = "${path.module}/../deploy/inventory.aws.ini"
  file_permission = "0644"
  content         = <<-EOT
    [cloud]
    cloud-vm-01 ansible_host=${aws_instance.cloud_vm.public_ip} ansible_user=${var.ssh_user}

    [cloud:vars]
    aws_region=${var.aws_region}
    s3_bucket=${aws_s3_bucket.videos.bucket}
    ddb_table=${aws_dynamodb_table.metadata.name}
    use_local_floci=false
    use_iam_role=${var.use_iam_role}
    enable_tls=true
    cloud_swap_mb=${var.swap_size_mb}
  EOT
}
