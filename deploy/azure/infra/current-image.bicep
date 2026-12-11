// Reads the image the app runs now, so reprovisioning doesn't reset it to the placeholder.
param appName string

resource app 'Microsoft.App/containerApps@2024-03-01' existing = {
  name: appName
}

output image string = app.properties.template.containers[0].image
