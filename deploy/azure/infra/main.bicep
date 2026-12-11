targetScope = 'subscription'

@minLength(1)
@maxLength(64)
@description('azd environment name; names the resource group and tags every resource.')
param environmentName string

@minLength(1)
@description('Azure region for all resources.')
param location string

@secure()
@description('API key callers present as x-api-key or Bearer. azd generates one unless ADRP_SERVE_API_KEY is set.')
@metadata({
  azd: {
    type: 'generate'
    config: { length: 48, noSpecial: true }
  }
})
param adrpApiKey string

@description('True once azd has deployed the adrp image, so reprovisioning keeps it.')
param adrpExists bool = false

@description('Optional. Pull records from registered SharePoint libraries every N seconds (0 = off).')
param pullEvery string = ''

@description('Optional. Folder pulled records are written to, for example /decisions/imported.')
param pullDestination string = ''

@description('Optional. 1 to confirm the registry scope on each pull.')
param pullConfirmScope string = ''

@description('Optional. 1 to accept records from registered authorities without a person per pull.')
param pullAcceptAuthority string = ''

@description('Optional. Recorded reason for that acceptance.')
param pullAcceptanceBasis string = ''

@description('Optional. Recorded name of the accepting service.')
param pullAcceptedBy string = ''

@description('Optional. Multi-tenant app for reading records in another tenant.')
param graphClientId string = ''

@description('Optional. Tenant that holds the records.')
param graphTenantId string = ''

@secure()
@description('Optional. Client secret for graphClientId, only where federation is impossible.')
param graphClientSecret string = ''

@description('Optional. OpenTelemetry collector for execute_tool spans.')
param otlpEndpoint string = ''

@description('Path in the image of an Agent Control Specification tool map, such as /policy-engines/acs.json')
param acsPolicies string = ''

@description('Path in the image of an AuthZEN gateway route map, such as /policy-engines/authzen-routes.json')
param authzenRoutes string = ''

var tags = { 'azd-env-name': environmentName }

resource rg 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: 'rg-${environmentName}'
  location: location
  tags: tags
}

module resources 'resources.bicep' = {
  name: 'adrp-resources'
  scope: rg
  params: {
    location: location
    tags: tags
    resourceToken: toLower(uniqueString(subscription().id, environmentName, location))
    adrpApiKey: adrpApiKey
    adrpExists: adrpExists
    pullEvery: pullEvery
    pullDestination: pullDestination
    pullConfirmScope: pullConfirmScope
    pullAcceptAuthority: pullAcceptAuthority
    pullAcceptanceBasis: pullAcceptanceBasis
    pullAcceptedBy: pullAcceptedBy
    graphClientId: graphClientId
    graphTenantId: graphTenantId
    graphClientSecret: graphClientSecret
    otlpEndpoint: otlpEndpoint
    acsPolicies: acsPolicies
    authzenRoutes: authzenRoutes
  }
}

output AZURE_RESOURCE_GROUP string = rg.name
output AZURE_CONTAINER_REGISTRY_ENDPOINT string = resources.outputs.registryLoginServer
output AZURE_CONTAINER_APPS_ENVIRONMENT_NAME string = resources.outputs.environmentName
output SERVICE_ADRP_NAME string = resources.outputs.appName
output ADRP_URL string = resources.outputs.appUrl
