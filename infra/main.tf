data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}
data "aws_region" "current" {}

locals {
  name       = var.project_name
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.region

  # A model id that starts with a geo prefix (us., eu., apac., global.) is a
  # cross-region inference profile; anything else is a foundation model id.
  inference_profile_prefixes = ["us.", "eu.", "apac.", "global."]
  is_inference_profile = anytrue([
    for prefix in local.inference_profile_prefixes : startswith(var.bedrock_model_id, prefix)
  ])
  foundation_model_id = (
    local.is_inference_profile
    ? join(".", slice(split(".", var.bedrock_model_id), 1, length(split(".", var.bedrock_model_id))))
    : var.bedrock_model_id
  )

  # Invoking through an inference profile requires permission on the profile
  # AND on the underlying foundation model in every region the profile can
  # route to, hence the region wildcard on the foundation-model ARN.
  bedrock_invoke_arns = concat(
    ["arn:${local.partition}:bedrock:*::foundation-model/${local.foundation_model_id}*"],
    local.is_inference_profile
    ? ["arn:${local.partition}:bedrock:${local.region}:${local.account_id}:inference-profile/${var.bedrock_model_id}"]
    : []
  )
}

data "archive_file" "lambda" {
  type        = "zip"
  source_dir  = "${path.module}/../src"
  output_path = "${path.module}/../dist/lambda.zip"
  excludes    = ["**/__pycache__", "**/*.pyc"]
}
