// #1572: build the guided Google definition from a JSON request on stdin
// ({ storeId, actor, origin, clientId, domain }) and print { domain, connection }.
// Used by tests/test_auth_oidc_assembly.py to install what the browser would send.
import { buildGoogleDefinition } from '../../frontend/portal/src/shell/googleSetup.js';

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { storeId, actor, origin, clientId, domain } = JSON.parse(Buffer.concat(chunks).toString());
console.log(JSON.stringify(buildGoogleDefinition({ clientId, domain, origin, storeId, actor })));
