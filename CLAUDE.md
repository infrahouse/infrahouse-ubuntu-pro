# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## First Steps

**Your first tool call in this repository MUST be reading .claude/CODING_STANDARD.md.
Do not read any other files, search, or take any actions until you have read it.**
This contains InfraHouse's comprehensive coding standards for Terraform, Python, and general formatting rules.

## Project Overview

This repository builds customized Ubuntu Pro AMIs for AWS with pre-installed InfraHouse tools. 
Builds run automatically every 6 hours via GitHub Actions to incorporate the latest Ubuntu Pro security updates.

## Architecture

The build process:
1. **GitHub Actions** (`.github/workflows/packer.yml`) triggers on schedule or manual dispatch, on any
   `["self-hosted", "Linux", "noble"]` runner, and unpacks AWS's session-manager-plugin (a pinned version, checked
   against its SHA-256) for Packer to use
2. **packer-build.py** orchestrates the build - retrieves SSH keys and parameters from AWS SSM Parameter Store, invokes Packer, stores the resulting AMI ID back in SSM
3. **packer.pkr.hcl** defines the Packer build configuration - filters for latest Canonical Ubuntu Pro base image.
   Packer launches the build instance with the instance profile `iam_instance_profile` and reaches it over SSH inside
   a Session Manager port-forwarding session (`ssh_interface = "session_manager"`), so the runner needs the internet
   but no route to the instance
4. **provision.sh** runs inside the instance to install packages, configure the InfraHouse APT repository, enable Ubuntu Pro features, and clean up for AMI optimization
5. **ami_retention.py** runs *before* the build in the same job, expiring old AMIs by age so the
   public-AMI quota slot the build needs exists by the time packer publishes

## Key Files

| File | Purpose |
|------|---------|
| `packer.pkr.hcl` | Packer build definition (HCL) - source AMI filter, instance type, output AMI config |
| `packer-build.py` | Python orchestration - SSM parameter handling, SSH key management, Packer invocation |
| `provision.sh` | Bash provisioning - package installation, repo setup, Ubuntu Pro enablement |
| `ami_retention.py` | Age-based AMI retention - unpublish at 30 days, deregister at 90 |

## Build Commands

```bash
# Full build (requires AWS credentials, SSM parameters, and session-manager-plugin on PATH)
python packer-build.py

# Manual Packer build (needs session-manager-plugin on PATH: Packer connects through Session Manager)
packer init .
packer build -var 'region=us-west-1' \
             -var 'ubuntu_codename=noble' \
             -var 'ssh_keypair_name=your-key' \
             -var 'ssh_private_key_file=/path/to/key.pem' \
             -var 'subnet_id=subnet-xxx' \
             -var 'security_group_id=sg-xxx' \
             -var 'iam_instance_profile=infrahouse-ubuntu-pro-build' \
             .
```

## AWS Integration

- **Region**: us-west-1 (default)
- **Authentication**: OIDC for GitHub Actions
- **SSM Parameters**:
  - `/infrahouse/ubuntu-pro/args` - Build configuration (SecureString), including the build instance's
    `iam_instance_profile`
  - `/infrahouse/ubuntu-pro/latest/{codename}` - Last built AMI ID (exempt from retention at any age)
