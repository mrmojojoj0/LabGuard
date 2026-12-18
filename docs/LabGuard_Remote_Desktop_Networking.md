# Browser Remote Desktop network setup

WebRTC mode carries browser video and input over WebRTC, so restrictive networks may need TURN. Compatibility (MJPEG) mode sends frames from the endpoint over its authenticated agent WebSocket; the server streams them to the browser over HTTPS. The browser posts input to the HTTPS API, and the server relays it over that same agent WebSocket. MJPEG mode does not need ICE or TURN. Cloudflare Tunnel carries the HTTPS and agent WebSocket traffic, but does not relay WebRTC media or data channels.

## Configure ICE servers

The server can provide STUN and TURN settings to the browser and endpoint when a LAB_ADMIN starts a Remote Desktop session. Configure these values in the server environment and restart the server:

```dotenv
LABGUARD_WEBRTC_STUN_URLS=stun:stun.example.net:3478
LABGUARD_WEBRTC_TURN_URLS=turns:turn.example.net:5349?transport=tcp
LABGUARD_WEBRTC_TURN_SHARED_SECRET=<same long random secret as coturn>
```

Configure at most one STUN URL and one TURN URL. STUN is optional and can help peers discover public mapped addresses. TURN is the relay fallback needed when direct ICE paths fail. The Python WebRTC library used by the server and endpoint supports one STUN and one TURN server per peer connection, so choose a TURN transport reachable by both (UDP, TCP, or TLS/TCP). LabGuard uses coturn's shared-secret REST credential format: the server keeps the shared secret and creates temporary credentials for each WebRTC session. Credentials are sent only to the authorized endpoint and initiating administrator and expire five minutes after the 60-minute session lease. Do not put the shared secret in dashboard configuration.

Configure coturn with the same shared secret, REST authentication, a realm, and an externally reachable relay address. For example, the relevant coturn settings include:

```ini
use-auth-secret
static-auth-secret=<same long random secret as LabGuard>
realm=turn.example.net
listening-port=3478
tls-listening-port=5349
min-port=49160
max-port=49200
cert=/path/to/fullchain.pem
pkey=/path/to/private-key.pem
```

Open the TURN listener ports and the configured relay port range on the TURN host and its network firewall. If coturn is behind NAT, configure its public/external address as well. The browser, endpoint, and LabGuard server must all be able to reach the TURN host. A TURN DNS name used here must resolve directly to coturn; a standard Cloudflare-proxied DNS record or Cloudflare Tunnel does not proxy TURN traffic.

STUN-only configuration can improve connectivity but cannot relay media through restrictive NATs. Without a reachable TURN server, some networks will still fail. Remote Screen is a separate view-only feature and continues to require directly routable host candidates.

## Rollout

Update and restart the LabGuard server, dashboard, and endpoint agents to use the MJPEG server relay. For WebRTC mode, the ICE settings are delivered in the authenticated session start flow; older agents reject the added settings. The application does not include or provision a coturn server, so the TURN host and its firewall/network rules must be deployed separately.
