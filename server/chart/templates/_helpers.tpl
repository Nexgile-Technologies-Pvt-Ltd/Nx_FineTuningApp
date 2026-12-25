{{- define "nx.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 50 | trimSuffix "-" }}
{{- end }}

{{/* Holds the name of the installation, so that two of them in one namespace share nothing. */}}
{{- define "nx.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 50 | trimSuffix "-" }}
{{- else if contains (include "nx.name" .) .Release.Name }}
{{- .Release.Name | trunc 50 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name (include "nx.name" .) | trunc 50 | trimSuffix "-" }}
{{- end }}
{{- end }}

{{- define "nx.selector" -}}
app.kubernetes.io/name: {{ include "nx.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "nx.labels" -}}
{{ include "nx.selector" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" }}
{{- end }}

{{- define "nx.image" -}}
{{- $name := .Values.image.repository }}
{{- if .Values.image.registry }}{{ $name = printf "%s/%s" (trimSuffix "/" .Values.image.registry) $name }}{{ end }}
{{- if .Values.image.digest }}
{{- printf "%s@%s" $name .Values.image.digest }}
{{- else }}
{{- printf "%s:%s" $name (default .Chart.AppVersion .Values.image.tag) }}
{{- end }}
{{- end }}

{{/* What the pod of the server, of the migration and of the test have in common. */}}
{{- define "nx.pod" -}}
automountServiceAccountToken: false
enableServiceLinks: false
{{- with .Values.serviceAccount }}
serviceAccountName: {{ . }}
{{- end }}
{{- with .Values.image.pullSecrets }}
imagePullSecrets:
  {{- range . }}
  - name: {{ . }}
  {{- end }}
{{- end }}
{{- with .Values.podSecurityContext }}
securityContext:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.priorityClassName }}
priorityClassName: {{ . }}
{{- end }}
{{- with .Values.nodeSelector }}
nodeSelector:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.tolerations }}
tolerations:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- with .Values.affinity }}
affinity:
  {{- toYaml . | nindent 2 }}
{{- end }}
{{- end }}

{{/* What every container has in common. */}}
{{- define "nx.program" -}}
image: {{ default (include "nx.image" .) .bundle }}
imagePullPolicy: {{ .Values.image.pullPolicy }}
{{- with .Values.securityContext }}
securityContext:
  {{- toYaml . | nindent 2 }}
{{- end }}
# Shows the reason of a failure in `kubectl describe pod`.
terminationMessagePolicy: FallbackToLogsOnError
{{- end }}

{{/* What agents call: the name of the ingress, or the one inside the cluster. */}}
{{- define "nx.gatewayAddress" -}}
{{- if and .Values.ingress.enabled .Values.ingress.gatewayHost -}}
http{{ if .Values.ingress.tlsSecretName }}s{{ end }}://{{ .Values.ingress.gatewayHost }}
{{- else -}}
http://{{ include "nx.fullname" . }}-gateway.{{ .Release.Namespace }}.svc:{{ .Values.service.gatewayPort }}
{{- end -}}
{{- end }}

{{/* The engine, and its helpers that use the database and the storage. */}}
{{- define "nx.container" -}}
{{ include "nx.program" . }}
env:
  - name: NX_GATEWAYS
    value: {{ include "nx.fullname" . }}-gateways
  - name: NX_GATEWAY_PORT
    value: {{ .Values.service.gatewayPort | quote }}
  - name: NX_GATEWAY_ADDRESS
    value: {{ include "nx.gatewayAddress" . }}
  - name: NX_INSTALLATION
    value: {{ printf "%s/%s" .Release.Namespace .Release.Name | quote }}
  - name: NX_TRACES_TO
    value: {{ .Values.telemetry.traces.endpoint | quote }}
  - name: NX_METRICS_PORT
    value: {{ ternary "17864" "" .Values.telemetry.metrics.enabled | quote }}
  - name: NX_LOG_CONTENT
    value: {{ ternary "1" "" .Values.logs.content | quote }}
  - name: NX_DATABASE_HOST
    value: {{ .Values.database.host | quote }}
  - name: NX_DATABASE_PORT
    value: {{ .Values.database.port | quote }}
  - name: NX_DATABASE_NAME
    value: {{ .Values.database.name | quote }}
  - name: NX_DATABASE_USER
    value: {{ .Values.database.user | quote }}
  - name: NX_DATABASE_TLS
    value: {{ .Values.database.tls | quote }}
  - name: NX_STORAGE_KIND
    value: {{ .Values.storage.kind | quote }}
  - name: NX_STORAGE_BUCKET
    value: {{ .Values.storage.bucket | quote }}
  - name: NX_STORAGE_PREFIX
    value: {{ .Values.storage.prefix | quote }}
  - name: NX_STORAGE_REGION
    value: {{ .Values.storage.region | quote }}
  - name: NX_STORAGE_ENDPOINT
    value: {{ .Values.storage.endpoint | quote }}
  {{- if .Values.backup.enabled }}
  - name: NX_BACKUP_KIND
    value: {{ .Values.backup.kind | quote }}
  - name: NX_BACKUP_BUCKET
    value: {{ .Values.backup.bucket | quote }}
  - name: NX_BACKUP_PREFIX
    value: {{ .Values.backup.prefix | quote }}
  - name: NX_BACKUP_REGION
    value: {{ .Values.backup.region | quote }}
  - name: NX_BACKUP_ENDPOINT
    value: {{ .Values.backup.endpoint | quote }}
  - name: NX_BACKUP_EVERY_MINUTES
    value: {{ .Values.backup.everyMinutes | quote }}
  - name: NX_BACKUP_KEEP_HOURS
    value: {{ .Values.backup.keepHours | quote }}
  - name: NX_BACKUP_KEEP_DAYS
    value: {{ .Values.backup.keepDays | quote }}
  {{- end }}
  {{- if .Values.signIn.enabled }}
  - name: NX_SIGN_IN
    value: "1"
  # The only secret that is a variable. It opens nothing any more once the first admin has signed in.
  - name: NX_SETUP_CODE
    valueFrom:
      secretKeyRef:
        name: {{ .Values.secretName }}
        key: setup-code
  {{- end }}
  {{- if .Values.ca.configMap }}
  - name: NX_CA_FILE
    value: /run/nx/ca/ca.crt
  {{- end }}
  {{- if .Values.offline.image }}
  - name: NX_BUNDLE
    value: "1"
  {{- end }}
  {{- with .Values.env }}
  {{- toYaml . | nindent 2 }}
  {{- end }}
{{- end }}

{{- define "nx.mounts" -}}
- name: data
  mountPath: /data
- name: tmp
  mountPath: /tmp
- name: secrets
  mountPath: /run/nx/secrets
  readOnly: true
{{- if .Values.ca.configMap }}
- name: ca
  mountPath: /run/nx/ca
  readOnly: true
{{- end }}
{{- end }}

{{- define "nx.volumes" -}}
- name: tmp
  emptyDir: {}
- name: secrets
  secret:
    secretName: {{ .Values.secretName }}
    defaultMode: 0440
{{- if .Values.ca.configMap }}
- name: ca
  configMap:
    name: {{ .Values.ca.configMap }}
    items:
      - key: {{ .Values.ca.key }}
        path: ca.crt
{{- end }}
{{- end }}
