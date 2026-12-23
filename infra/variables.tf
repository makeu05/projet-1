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
  description = "Gabarit EC2 pour l'agregateur FastAPI et les workers IA Cloud (4 Go RAM)"
  type        = string
  default     = "t3.medium"
}

variable "swap_size_mb" {
  description = "Taille du fichier swap en Mo sur l'instance EC2 (0 pour desactiver)"
  type        = number
  default     = 2048
}

variable "allowed_ssh_cidr" {
  description = "Plage IP CIDR autorisee en SSH (127.0.0.1/32 ferme SSH par defaut)"
  type        = string
  default     = "127.0.0.1/32"

  validation {
    condition     = can(cidrhost(var.allowed_ssh_cidr, 0)) && var.allowed_ssh_cidr != "0.0.0.0/0"
    error_message = "allowed_ssh_cidr doit etre un CIDR IPv4 valide et ne peut pas etre ouvert a 0.0.0.0/0."
  }
}

variable "key_name" {
  description = "Nom d'une paire de cles SSH EC2 existante (ignore si ssh_public_key est fourni)"
  type        = string
  default     = ""
}

variable "ssh_public_key" {
  description = "Cle publique SSH optionnelle pour creer automatiquement une ressource aws_key_pair"
  type        = string
  default     = ""
}

variable "use_iam_role" {
  description = "Attacher un profil d'instance IAM moindre privilege a EC2 (recommande)"
  type        = bool
  default     = true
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

variable "allowed_web_cidr" {
  description = "CIDR autorise sur 80 et 443 (vide : meme CIDR que SSH)"
  type        = string
  default     = ""
}
