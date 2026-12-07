output "cloud_public_ip" {
  description = "Adresse IP publique de la VM Cloud EC2"
  value       = aws_instance.cloud_vm.public_ip
}

output "cloud_dashboard_url" {
  description = "URL publique HTTPS du tableau de bord Web Viewer"
  value       = "https://${aws_instance.cloud_vm.public_ip}/"
}

output "cloud_ingest_url" {
  description = "URL d'ingestion HTTPS a renseigner dans deploy/group_vars/edge/vars.yml"
  value       = "https://${aws_instance.cloud_vm.public_ip}/api/segments"
}

output "s3_bucket_name" {
  description = "Nom du bucket S3 cree"
  value       = aws_s3_bucket.videos.bucket
}

output "dynamodb_table_name" {
  description = "Nom de la table DynamoDB creee"
  value       = aws_dynamodb_table.metadata.name
}
