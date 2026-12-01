# Production email: shared mailbox with managed identity

For testing, the workflow sends with the Office 365 Outlook connector (sendMode `outlook`), signed in as you.
For production, it sends from a shared mailbox with the Logic App's managed identity (sendMode `graph`): no user
account, no secret, and the identity can send only from that mailbox.

## Steps for the Exchange administrator
1. Create a shared mailbox, for example `finops-reports@infineum.com`. A shared mailbox needs no licence up to 50 GB.
2. Give the Logic App's managed identity permission to send **only** from that mailbox, using Exchange
   **RBAC for Applications** (Microsoft Learn: "Role Based Access Control for Applications in Exchange Online"):
   - register the identity as a service principal in Exchange;
   - create a management scope that covers only `finops-reports@infineum.com`;
   - assign the **Application Mail.Send** role to the identity with that scope;
   - confirm with `Test-ServicePrincipalAuthorization`: the permission applies to that mailbox and no other.
   The identity's object ID is the `workflowPrincipalId` output when the Logic App is created.

## Then in the parameter file
```json
"sendMode": { "value": "graph" },
"senderMailbox": { "value": "finops-reports@infineum.com" }
```
Update the Logic App with `scripts/setup-logicapp.ps1`. Nothing else changes.
