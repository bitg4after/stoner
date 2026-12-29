//! Wire format shared with src/stoner/relay/wire.py.
use aws_lc_rs::{
    aead, agreement, digest, hkdf,
    signature::{Ed25519KeyPair, KeyPair},
};
use data_encoding::{BASE32_NOPAD, BASE64URL_NOPAD as B64, HEXLOWER_PERMISSIVE};
use regex::Regex;
use serde_json::{json, Value};
use std::{
    collections::VecDeque,
    ffi::OsStr,
    fs::OpenOptions,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    time::{SystemTime, UNIX_EPOCH},
};

fn key(v: &Value) -> Option<[u8; 32]> {
    HEXLOWER_PERMISSIVE
        .decode(v.as_str()?.as_bytes())
        .ok()?
        .try_into()
        .ok()
}

fn encrypt(args: &Value, recipient: &[u8; 32]) -> Option<String> {
    let eph = agreement::PrivateKey::generate(&agreement::X25519).ok()?;
    let public = eph.compute_public_key().ok()?;
    let peer = agreement::UnparsedPublicKey::new(&agreement::X25519, recipient);
    let salt = hkdf::Salt::new(hkdf::HKDF_SHA256, &[public.as_ref(), recipient].concat());
    let algorithm = &aead::CHACHA20_POLY1305;
    let secret = agreement::agree(&eph, peer, (), |shared| Ok(salt.extract(shared))).ok()?;
    let expanded = secret.expand(&[b"agentnet/0 seal v1"], algorithm).ok()?;
    let cipher = aead::LessSafeKey::new(expanded.into());
    let mut body = serde_json::to_vec(&json!({"id":args["id"],"text":args["text"]})).ok()?;
    let aad = aead::Aad::from([b"agentnet/0 seal".as_slice(), recipient].concat());
    // Every message uses a fresh ephemeral key, as required by seal v1.
    cipher
        .seal_in_place_append_tag(aead::Nonce::assume_unique_for_key([0; 12]), aad, &mut body)
        .ok()?;
    Some(B64.encode(&[&[1], public.as_ref(), &body].concat()))
}

// Retain only digests and signed ciphertext so a retry can reuse the exact request.
#[derive(Default)]
pub struct Cache(VecDeque<(digest::Digest, Value)>);

impl Cache {
    pub fn request(&mut self, args: &Value, path: &OsStr) -> Option<Value> {
        let file = OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(path)
            .ok()?;
        let meta = file.metadata().ok()?;
        if !meta.is_file() || meta.uid() != unsafe { libc::getuid() } || meta.mode() & 0o077 != 0 {
            return None;
        }
        let cfg: Value = serde_json::from_reader(file).ok()?;
        let addr = cfg["from"].as_str()?;
        let (user, agent) = addr.split_once('/')?;
        if !Regex::new(&format!("^{}/{}$", super::USER, super::AGENT))
            .ok()?
            .is_match(addr)
        {
            return None;
        }
        let mut dest = args["to"].as_str()?.to_owned();
        if let Some(name) = args["to_agent"].as_str() {
            dest.push('/');
            dest.push_str(name);
        }
        let recipient = key(&cfg["recipients"][dest])?;
        let signer = Ed25519KeyPair::from_seed_unchecked(&key(&cfg["sign_seed"])?).ok()?;
        let fp_hash = digest::digest(
            &digest::SHA256,
            &[
                b"stoner-relay/1 fingerprint\n".as_slice(),
                addr.as_bytes(),
                b"\n",
                signer.public_key().as_ref(),
                &key(&cfg["seal_public"])?,
            ]
            .concat(),
        );
        let fp = BASE32_NOPAD
            .encode(&fp_hash.as_ref()[..16])
            .to_ascii_lowercase();
        let id = digest::digest(
            &digest::SHA256,
            &[args.to_string().as_bytes(), &recipient, fp.as_bytes()].concat(),
        );
        if let Some((_, cached)) = self.0.iter().find(|(d, _)| d.as_ref() == id.as_ref()) {
            return Some(cached.clone());
        }
        let now = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs();
        let mut inner = args.clone();
        inner.as_object_mut()?.remove("text");
        inner["from"] = json!(user);
        inner["from_agent"] = json!(agent);
        inner["auto"] = json!(true);
        inner["created_at"] = json!(now);
        inner["expires_at"] = json!(now + 86400);
        inner["sealed"] = json!(encrypt(args, &recipient)?);
        let payload = serde_json::to_vec(&inner).ok()?;
        let sig = signer.sign(&[b"stoner-relay/1 message\n".as_slice(), &payload].concat());
        let request = json!({"id":args["id"],"to":args["to"],"to_agent":args["to_agent"],
            "reply_to":args["reply_to"],"key":fp,"payload":B64.encode(&payload),"sig":B64.encode(sig.as_ref())});
        if self.0.len() == 64 {
            self.0.pop_front();
        }
        self.0.push_back((id, request.clone()));
        Some(request)
    }
}
