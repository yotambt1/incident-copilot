{{- define "ic.labels" -}}
app.kubernetes.io/name: incident-copilot
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}
