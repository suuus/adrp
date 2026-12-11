package main

// Added for the ADRP sample: registers ADRP as a PDP the gateway can select with
// the x_authzen_gateway_pdp header. The interop authorizer is otherwise unchanged.

import "os"

func init() {
	if url := os.Getenv("ADRP_PDP_URL"); url != "" {
		pdps["ADRP"] = url
	}
}
