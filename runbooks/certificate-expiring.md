# CertificateExpiringSoon

A TLS certificate expires within 14 days.

## Check
- `kubectl get certificate -A` (cert-manager) and the Ready condition
- `kubectl describe certificaterequest`: ACME challenge errors, DNS problems

## Fix
- Fix the challenge (DNS record, ingress class) and let cert-manager renew it
- For a manual certificate: renew it and update the Secret
