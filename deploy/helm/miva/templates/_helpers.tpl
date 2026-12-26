{{- define "miva.labels" -}}
app.kubernetes.io/part-of: miva
app.kubernetes.io/managed-by: {{ .Release.Service }}
miva.io/environment: {{ .Values.global.environment }}
{{- end }}

{{- define "miva.image" -}}
{{ required "global.imageRepository is required" .root.Values.global.imageRepository }}/{{ .image }}:{{ required "global.imageTag is required" .root.Values.global.imageTag }}
{{- end }}

{{- /* Secrets arrive as files (Secret Manager CSI add-on), one per secret, named by its env var. This exports each
     as that env var, then runs the service: MIVA's settings read env vars, so no code knows about the mount. */ -}}
{{- define "miva.secretsEntrypoint" -}}
- /bin/sh
- -c
- 'for f in {{ .Values.global.secretsMount }}/*; do [ -f "$f" ] && export "$(basename "$f")=$(cat "$f")"; done; exec "$@"'
- --
{{- end }}

{{- define "miva.nodeSelector" -}}
{{- if .Values.global.spot }}
nodeSelector:
  cloud.google.com/gke-spot: "true"
terminationGracePeriodSeconds: 25
{{- end }}
{{- end }}

{{- define "miva.podSecurity" -}}
securityContext:
  runAsNonRoot: true
  runAsUser: {{ .uid }}
  runAsGroup: {{ .uid }}
  fsGroup: {{ .uid }}
  seccompProfile:
    type: RuntimeDefault
{{- end }}

{{- define "miva.containerSecurity" -}}
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: {{ .readOnly }}
  capabilities:
    drop: ["ALL"]
{{- end }}

{{- define "miva.secretProviderClass" -}}
apiVersion: secrets-store.csi.x-k8s.io/v1
kind: SecretProviderClass
metadata:
  name: {{ .name }}
  namespace: {{ .namespace }}
  labels:
    {{- include "miva.labels" .root | nindent 4 }}
spec:
  provider: gke
  parameters:
    secrets: |
      {{- range .secrets }}
      - resourceName: "projects/{{ $.root.Values.global.project }}/secrets/{{ . }}/versions/latest"
        path: "{{ . }}"
      {{- end }}
{{- end }}

