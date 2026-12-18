use std::path::PathBuf;

const DOCKER_PROTO: &str = "proto/weblog.proto";
const REPOSITORY_PROTO: &str = "../../../../grpc/weblog.proto";

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let proto = [DOCKER_PROTO, REPOSITORY_PROTO]
        .into_iter()
        .map(PathBuf::from)
        .find(|path| path.exists())
        .ok_or("weblog.proto not found")?;
    let proto_dir = proto
        .parent()
        .ok_or("weblog.proto has no parent directory")?;

    std::env::set_var("PROTOC", protoc_bin_vendored::protoc_bin_path()?);
    println!("cargo:rerun-if-changed={}", proto.display());

    tonic_prost_build::configure().compile_protos(
        &[proto.as_path()],
        &[proto_dir, protoc_bin_vendored::include_path()?.as_path()],
    )?;
    Ok(())
}
