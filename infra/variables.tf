variable "aws_region" {
  description = "Region AWS cible pour le plan Cloud VidP-Edge"
  type        = string
  default     = "eu-west-3"
}

variable "project_name" {
  description = "Prefixe des ressources AWS du projet"
  type        = string
  default     = "vidp-edge"
}

variable "instance_type" {
  description = "Gabarit EC2 pour l'agregateur FastAPI et les workers IA Cloud"
  type        = string
  default     = "t3.small"
}

variable "allowed_ssh_cidr" {
  description = "Plage IP autorisee en SSH (restreindre a l'IP operateur en production)"
  type        = string
  default     = "0.0.0.0/0"
}

variable "key_name" {
  description = "Nom de la paire de cles SSH EC2 existante (optionnel si acces SSM)"
  type        = string
  default     = ""
}

variable "ssh_user" {
  description = "Utilisateur SSH de l'image Ubuntu 24.04"
  type        = string
  default     = "ubuntu"
}

variable "s3_retention_days" {
  description = "Duree de retention des clips video dans S3 (en jours)"
  type        = number
  default     = 7
}
