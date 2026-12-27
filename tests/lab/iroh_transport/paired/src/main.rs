use std::{fs, io::Write, net::Ipv4Addr, path::Path, str::FromStr, sync::Arc, time::Duration};

use anyhow::{Context, Result, bail, ensure};
use iroh::{
    Endpoint, EndpointAddr, EndpointId, SecretKey,
    endpoint::{Connection, presets},
};
use iroh_tickets::endpoint::EndpointTicket;
use tokio::{
    io,
    net::{TcpListener, TcpStream},
    sync::Semaphore,
    time::timeout,
};

const ALPN: &[u8] = b"al-lab/paired-route/1";
const PHONE_PORTS: [u16; 2] = [38765, 38766];
const SETUP_TIMEOUT: Duration = Duration::from_secs(12);
const MAX_CONNECTIONS: usize = 32;

fn write_new(path: &Path, contents: &[u8]) -> Result<()> {
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    options.open(path)?.write_all(contents)?;
    Ok(())
}

fn load_key(path: &str) -> Result<SecretKey> {
    SecretKey::from_str(fs::read_to_string(path)?.trim()).context("invalid key file")
}

async fn relay_endpoint(key: SecretKey, accept: bool) -> Result<Endpoint> {
    let mut builder = Endpoint::builder(presets::N0)
        .clear_ip_transports()
        .clear_address_lookup()
        .secret_key(key);
    if accept {
        builder = builder.alpns(vec![ALPN.to_vec()]);
    }
    Ok(builder.bind().await?)
}

async fn bridge(
    connection: Connection,
    socket: &mut TcpStream,
    send: iroh::endpoint::SendStream,
    recv: iroh::endpoint::RecvStream,
) -> Result<()> {
    let mut stream = io::join(recv, send);
    io::copy_bidirectional(socket, &mut stream).await?;
    let (_, send) = stream.into_inner();
    timeout(SETUP_TIMEOUT, send.stopped()).await??;
    drop(connection);
    Ok(())
}

#[cfg(test)]
mod tests;

async fn upstream(connection: Connection, authorized: EndpointId, ports: [u16; 2]) -> Result<()> {
    if connection.remote_id() != authorized {
        connection.close(1u32.into(), b"unpaired");
        bail!("unpaired client");
    }
    let (send, mut recv) = timeout(SETUP_TIMEOUT, connection.accept_bi()).await??;
    let mut service = [0u8];
    timeout(SETUP_TIMEOUT, recv.read_exact(&mut service)).await??;
    let port = ports
        .get(usize::from(service[0]))
        .context("unknown service")?;
    let mut socket = timeout(
        SETUP_TIMEOUT,
        TcpStream::connect((Ipv4Addr::LOCALHOST, *port)),
    )
    .await??;
    bridge(connection, &mut socket, send, recv).await
}

async fn serve(endpoint: Endpoint, authorized: EndpointId, ports: [u16; 2]) {
    let slots = Arc::new(Semaphore::new(MAX_CONNECTIONS));
    while let Some(incoming) = endpoint.accept().await {
        let Ok(slot) = slots.clone().try_acquire_owned() else {
            incoming.refuse();
            continue;
        };
        tokio::spawn(async move {
            let _slot = slot;
            if let Ok(Ok(connection)) = timeout(SETUP_TIMEOUT, incoming).await {
                let _ = upstream(connection, authorized, ports).await;
            }
        });
    }
}

async fn forward(
    endpoint: Endpoint,
    target: EndpointAddr,
    listener: TcpListener,
    service: u8,
) -> Result<()> {
    let slots = Arc::new(Semaphore::new(MAX_CONNECTIONS));
    loop {
        let (mut socket, _) = listener.accept().await?;
        let Ok(slot) = slots.clone().try_acquire_owned() else {
            continue;
        };
        let endpoint = endpoint.clone();
        let target = target.clone();
        tokio::spawn(async move {
            let _slot = slot;
            let connection = timeout(SETUP_TIMEOUT, endpoint.connect(target, ALPN)).await??;
            let (mut send, recv) = timeout(SETUP_TIMEOUT, connection.open_bi()).await??;
            send.write_all(&[service]).await?;
            bridge(connection, &mut socket, send, recv).await
        });
    }
}

#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.as_slice() {
        [command, private] if command == "keygen" => {
            let key = SecretKey::generate();
            write_new(Path::new(private), hex::encode(key.to_bytes()).as_bytes())?;
            println!("{}", key.public());
        }
        [command, private, client, api, push, output] if command == "serve" => {
            let authorized = client.parse()?;
            let ports: [u16; 2] = [api.parse()?, push.parse()?];
            ensure!(
                !ports.contains(&0) && ports[0] != ports[1],
                "expected two distinct service ports"
            );
            let endpoint = relay_endpoint(load_key(private)?, true).await?;
            timeout(Duration::from_secs(30), endpoint.online())
                .await
                .context("relay unavailable")?;
            let addr = endpoint.addr();
            ensure!(addr.relay_urls().next().is_some(), "missing relay address");
            write_new(
                Path::new(output),
                EndpointTicket::new(addr).to_string().as_bytes(),
            )?;
            serve(endpoint, authorized, ports).await;
        }
        [command, private, server, ticket] if command == "connect" => {
            let authorized: EndpointId = server.parse()?;
            let target: EndpointTicket = fs::read_to_string(ticket)?.trim().parse()?;
            let addr = target.endpoint_addr();
            ensure!(
                addr.id == authorized && addr.relay_urls().next().is_some(),
                "unexpected host ticket"
            );
            let api = TcpListener::bind((Ipv4Addr::LOCALHOST, PHONE_PORTS[0])).await?;
            let push = TcpListener::bind((Ipv4Addr::LOCALHOST, PHONE_PORTS[1])).await?;
            let endpoint = relay_endpoint(load_key(private)?, false).await?;
            tokio::try_join!(
                forward(endpoint.clone(), addr.clone(), api, 0),
                forward(endpoint, addr.clone(), push, 1)
            )?;
        }
        _ => bail!(
            "keygen KEY_FILE | serve KEY_FILE CLIENT_ID API_PORT PUSH_PORT TICKET_FILE | connect KEY_FILE HOST_ID TICKET_FILE"
        ),
    }
    Ok(())
}
