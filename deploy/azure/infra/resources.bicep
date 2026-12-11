param location string
param tags object
param resourceToken string
@secure()
param adrpApiKey string
param adrpExists bool
param pullEvery string
param pullDestination string
param pullConfirmScope string
param pullAcceptAuthority string
param pullAcceptanceBasis string
param pullAcceptedBy string
param graphClientId string
param graphTenantId string
@secure()
param graphClientSecret string
param otlpEndpoint string
param acsPolicies string
param authzenRoutes string

var appName = 'adrp-${resourceToken}'
var placeholderImage = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${resourceToken}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  #disable-next-line BCP334 // resourceToken is always 13 characters
  name: 'cr${resourceToken}'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: {
    adminUserEnabled: false
  }
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-${resourceToken}'
  location: location
  tags: tags
}

// AcrPull is granted to a user-assigned identity before the app exists, so the
// first revision never races role propagation.
resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(registry.id, identity.id, 'acrpull')
  scope: registry
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${resourceToken}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

module current 'current-image.bicep' = if (adrpExists) {
  name: 'adrp-current-image'
  params: { appName: appName }
}

var secrets = concat(
  [{ name: 'api-key', value: adrpApiKey }],
  empty(graphClientSecret) ? [] : [{ name: 'graph-secret', value: graphClientSecret }]
)

var env = concat(
  [
    { name: 'ADRP_SERVE_API_KEY', secretRef: 'api-key' }
    { name: 'ADRP_LEDGER', value: '/tmp/adrp-ledger.jsonl' }
    { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
  ],
  empty(pullEvery) ? [] : [{ name: 'ADRP_PULL_EVERY', value: pullEvery }],
  empty(pullDestination) ? [] : [{ name: 'ADRP_PULL_DESTINATION', value: pullDestination }],
  empty(pullConfirmScope) ? [] : [{ name: 'ADRP_PULL_CONFIRM_SCOPE', value: pullConfirmScope }],
  empty(pullAcceptAuthority) ? [] : [{ name: 'ADRP_PULL_ACCEPT_AUTHORITY', value: pullAcceptAuthority }],
  empty(pullAcceptanceBasis) ? [] : [{ name: 'ADRP_PULL_ACCEPTANCE_BASIS', value: pullAcceptanceBasis }],
  empty(pullAcceptedBy) ? [] : [{ name: 'ADRP_PULL_ACCEPTED_BY', value: pullAcceptedBy }],
  empty(acsPolicies) ? [] : [{ name: 'ADRP_ACS_POLICIES', value: acsPolicies }],
  empty(authzenRoutes) ? [] : [{ name: 'ADRP_AUTHZEN_ROUTES', value: authzenRoutes }],
  empty(graphClientId) ? [] : [{ name: 'ADRP_GRAPH_CLIENT_ID', value: graphClientId }],
  empty(graphTenantId) ? [] : [{ name: 'ADRP_GRAPH_TENANT_ID', value: graphTenantId }],
  empty(graphClientSecret) ? [] : [{ name: 'ADRP_GRAPH_CLIENT_SECRET', secretRef: 'graph-secret' }],
  empty(otlpEndpoint) ? [] : [{ name: 'OTEL_EXPORTER_OTLP_ENDPOINT', value: otlpEndpoint }]
)

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: appName
  location: location
  tags: union(tags, { 'azd-service-name': 'adrp' })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  dependsOn: [acrPull]
  properties: {
    managedEnvironmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8088
        transport: 'auto'
      }
      registries: [
        {
          server: registry.properties.loginServer
          identity: identity.id
        }
      ]
      secrets: secrets
    }
    template: {
      containers: [
        {
          name: 'adrp'
          image: adrpExists ? current!.outputs.image : placeholderImage
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: env
        }
      ]
      // One replica keeps background pulls current and avoids cold starts.
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
}

output registryLoginServer string = registry.properties.loginServer
output environmentName string = environment.name
output appName string = app.name
output appUrl string = 'https://${app.properties.configuration.ingress.fqdn}'
