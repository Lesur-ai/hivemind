// #1572: build the guided Google definition from a JSON request on stdin
// ({ storeId, actor, origin, clientId, domain }) and print { domain, connection }.
// Used by tests/test_google_setup_definition_1572.py to check the server accepts it.
import { buildGoogleDefinition } from '../../frontend/portal/src/shell/googleSetup.js';

const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const { storeId, actor, origin, clientId, domain } = JSON.parse(Buffer.concat(chunks).toString());
console.log(JSON.stringify(buildGoogleDefinition({ clientId, domain, origin, storeId, actor })));
