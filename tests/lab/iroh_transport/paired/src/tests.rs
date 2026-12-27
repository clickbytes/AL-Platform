use super::*;
use tokio::io::{AsyncReadExt, AsyncWriteExt};

async fn local_endpoint() -> Result<Endpoint> {
    Ok(Endpoint::builder(presets::N0)
        .clear_ip_transports()
        .clear_relay_transports()
        .clear_address_lookup()
        .alpns(vec![ALPN.to_vec()])
        .bind_addr("127.0.0.1:0")?
        .bind()
        .await?)
}

#[tokio::test]
async fn phone_loopback_forwards_request_and_response() -> Result<()> {
    let host = local_endpoint().await?;
    let phone = local_endpoint().await?;
    let target = EndpointAddr::new(host.id()).with_ip_addr(host.bound_sockets()[0]);
    let api = local_listener().await?;
    let push = local_listener().await?;
    let server = tokio::spawn(serve(
        host.clone(),
        phone.id(),
        [api.local_addr()?.port(), push.local_addr()?.port()],
    ));
    let device_listener = local_listener().await?;
    let device_addr = device_listener.local_addr()?;
    let client = tokio::spawn(forward(phone.clone(), target, device_listener, 0));
    let backend = async {
        let (mut socket, _) = api.accept().await?;
        let mut request = Vec::new();
        socket.read_to_end(&mut request).await?;
        ensure!(request == b"status", "backend received incorrect request");
        socket.write_all(b"exit 23").await?;
        socket.shutdown().await?;
        Ok::<(), anyhow::Error>(())
    };
    let consumer = async {
        let mut socket = TcpStream::connect(device_addr).await?;
        socket.write_all(b"status").await?;
        socket.shutdown().await?;
        let mut reply = Vec::new();
        socket.read_to_end(&mut reply).await?;
        ensure!(reply == b"exit 23", "phone received incorrect response");
        Ok::<(), anyhow::Error>(())
    };
    timeout(SETUP_TIMEOUT, async { tokio::try_join!(backend, consumer) }).await??;
    client.abort();
    host.close().await;
    server.await?;
    Ok(())
}

async fn local_listener() -> Result<TcpListener> {
    Ok(TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await?)
}

async fn request(peer: Endpoint, host: EndpointAddr, service: u8) -> Result<Vec<u8>> {
    let connection = peer.connect(host, ALPN).await?;
    let (mut send, mut recv) = connection.open_bi().await?;
    send.write_all(&[service]).await?;
    send.finish()?;
    Ok(recv.read_to_end(32).await?)
}

#[tokio::test]
async fn only_paired_client_reaches_selected_loopback_services() -> Result<()> {
    let host = local_endpoint().await?;
    let paired = local_endpoint().await?;
    let unpaired = local_endpoint().await?;
    let target = EndpointAddr::new(host.id()).with_ip_addr(host.bound_sockets()[0]);
    let api = local_listener().await?;
    let push = local_listener().await?;
    let server = tokio::spawn(serve(
        host.clone(),
        paired.id(),
        [api.local_addr()?.port(), push.local_addr()?.port()],
    ));
    let denied = timeout(SETUP_TIMEOUT, request(unpaired, target.clone(), 0)).await?;
    ensure!(denied.is_err(), "unpaired connection accepted");
    let unknown = timeout(SETUP_TIMEOUT, request(paired.clone(), target.clone(), 2)).await?;
    ensure!(unknown.is_err(), "unknown selector accepted");
    for service in [&api, &push] {
        ensure!(
            timeout(Duration::from_millis(100), service.accept())
                .await
                .is_err(),
            "unexpected upstream connection"
        );
    }
    for (index, listener, expected) in [(0, api, b"api".as_slice()), (1, push, b"push".as_slice())]
    {
        let response = async {
            let (mut socket, _) = listener.accept().await?;
            socket.write_all(expected).await?;
            socket.shutdown().await
        };
        let (sent, received) = timeout(SETUP_TIMEOUT, async {
            tokio::join!(response, request(paired.clone(), target.clone(), index))
        })
        .await?;
        sent?;
        ensure!(received? == expected, "wrong upstream service");
    }
    host.close().await;
    server.await?;
    Ok(())
}
