"""Modulo Certificados: guardar certificados (chave privada cifrada, certificado e cadeia), exportar em PEM completo
(chave + certificado + subCA + CA), CRT + KEY, PFX/P12, CER (DER) e P7B; validade com avisos; servidores (Apache,
nginx, Tomcat, IIS...) verificados pela rede; ferramentas (SSL Checker, CSR/Certificate Decoder, Key Matcher,
Converter). Tudo com a biblioteca cryptography; o 'openssl x509 -text' usa o binario openssl se existir.
"""
import datetime as dt
import hashlib
import ipaddress
import json
import logging
import re
import shutil
import socket
import ssl
import subprocess
import time

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa
from cryptography.hazmat.primitives.serialization import pkcs7, pkcs12
from cryptography.x509.oid import ExtensionOID, NameOID

from . import crypto, store

log = logging.getLogger(__name__)

PEM_CERT_RE = re.compile(rb"-----BEGIN (?:X509 |TRUSTED )?CERTIFICATE-----.+?-----END (?:X509 |TRUSTED )?CERTIFICATE-----", re.S)
PEM_KEY_RE = re.compile(rb"-----BEGIN (?:RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----.+?-----END (?:RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----", re.S)
PEM_CSR_RE = re.compile(rb"-----BEGIN (?:NEW )?CERTIFICATE REQUEST-----.+?-----END (?:NEW )?CERTIFICATE REQUEST-----", re.S)
PEM_P7_RE = re.compile(rb"-----BEGIN PKCS7-----.+?-----END PKCS7-----", re.S)
HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
TIPOS_SERVIDOR = {"apache": ("Apache", 443), "nginx": ("nginx", 443), "tomcat": ("Tomcat", 8443), "iis": ("IIS", 443),
                  "outro": ("Outro (TLS)", 443)}


class ErroCert(Exception):
    pass


def _b(x) -> bytes:
    return x.encode() if isinstance(x, str) else (x or b"")


def agora() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


# ============================================================================ leitura (PEM, DER, P7B, PFX)
def ler(dados, password: str = "") -> dict:
    """Le tudo o que houver: certificados, chaves privadas e CSRs. PEM (varios blocos), DER, PKCS#7 e PKCS#12."""
    b = _b(dados).strip()
    out = {"certs": [], "chaves": [], "csrs": [], "avisos": []}
    if not b:
        return out
    pw = password.encode() if password else None
    if b"-----BEGIN" in b:
        for m in PEM_CERT_RE.findall(b):
            try:
                out["certs"].append(x509.load_pem_x509_certificate(m))
            except ValueError as exc:
                out["avisos"].append(f"certificado PEM inválido: {exc}")
        for m in PEM_KEY_RE.findall(b):
            try:
                out["chaves"].append(serialization.load_pem_private_key(m, password=pw))
            except TypeError:
                raise ErroCert("A chave privada está cifrada: indique a password.") from None
            except ValueError as exc:
                raise ErroCert(f"Chave privada inválida ou password errada: {exc}") from None
        for m in PEM_CSR_RE.findall(b):
            out["csrs"].append(x509.load_pem_x509_csr(m))
        for m in PEM_P7_RE.findall(b):
            out["certs"] += pkcs7.load_pem_pkcs7_certificates(m)
        if not (out["certs"] or out["chaves"] or out["csrs"]):
            raise ErroCert("Não encontrei blocos -----BEGIN ... ----- válidos.")
        return out
    # binario: DER (certificado, chave, CSR), PKCS#7 ou PKCS#12
    for tentativa in (lambda: out["certs"].append(x509.load_der_x509_certificate(b)),
                      lambda: out["certs"].extend(pkcs7.load_der_pkcs7_certificates(b)),
                      lambda: out["csrs"].append(x509.load_der_x509_csr(b)),
                      lambda: out["chaves"].append(serialization.load_der_private_key(b, password=pw))):
        try:
            tentativa()
            return out
        except (ValueError, TypeError):
            continue
    try:
        k, c, extra = pkcs12.load_key_and_certificates(b, pw)
    except ValueError as exc:
        raise ErroCert("Formato não reconhecido (PEM, DER, P7B ou PFX/P12). Se for PFX, confirme a password."
                       + (f" ({exc})" if "password" in str(exc).lower() or "mac" in str(exc).lower() else "")) from None
    if k:
        out["chaves"].append(k)
    if c:
        out["certs"].append(c)
    out["certs"] += list(extra or [])
    return out


# ============================================================================ informacao
def _nome(n: x509.Name, oid) -> str:
    return ", ".join(a.value for a in n.get_attributes_for_oid(oid))


def nome_txt(n: x509.Name) -> str:
    partes = []
    for oid, r in ((NameOID.COMMON_NAME, "CN"), (NameOID.ORGANIZATION_NAME, "O"), (NameOID.ORGANIZATIONAL_UNIT_NAME, "OU"),
                   (NameOID.LOCALITY_NAME, "L"), (NameOID.STATE_OR_PROVINCE_NAME, "ST"), (NameOID.COUNTRY_NAME, "C")):
        v = _nome(n, oid)
        if v:
            partes.append(f"{r}={v}")
    return ", ".join(partes) or n.rfc4514_string()


def _san(obj) -> list[str]:
    try:
        ext = obj.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME).value
    except x509.ExtensionNotFound:
        return []
    out = [f"DNS:{v}" for v in ext.get_values_for_type(x509.DNSName)]
    out += [f"IP:{v}" for v in ext.get_values_for_type(x509.IPAddress)]
    out += [f"email:{v}" for v in ext.get_values_for_type(x509.RFC822Name)]
    return out


def tipo_chave(pk) -> str:
    if isinstance(pk, rsa.RSAPublicKey | rsa.RSAPrivateKey):
        return f"RSA {pk.key_size} bits"
    if isinstance(pk, ec.EllipticCurvePublicKey | ec.EllipticCurvePrivateKey):
        return f"EC {pk.curve.name}"
    if isinstance(pk, ed25519.Ed25519PublicKey | ed25519.Ed25519PrivateKey):
        return "Ed25519"
    if isinstance(pk, ed448.Ed448PublicKey | ed448.Ed448PrivateKey):
        return "Ed448"
    if isinstance(pk, dsa.DSAPublicKey | dsa.DSAPrivateKey):
        return f"DSA {pk.key_size} bits"
    return type(pk).__name__


def _datas(c) -> tuple[dt.datetime, dt.datetime]:
    nb = getattr(c, "not_valid_before_utc", None) or c.not_valid_before.replace(tzinfo=dt.timezone.utc)
    na = getattr(c, "not_valid_after_utc", None) or c.not_valid_after.replace(tzinfo=dt.timezone.utc)
    return nb, na


def e_ca(c) -> bool:
    try:
        return bool(c.extensions.get_extension_for_oid(ExtensionOID.BASIC_CONSTRAINTS).value.ca)
    except x509.ExtensionNotFound:
        return c.issuer == c.subject


def info(c: x509.Certificate) -> dict:
    nb, na = _datas(c)
    dias = (na - agora()).days
    try:
        sig = c.signature_hash_algorithm.name.upper() if c.signature_hash_algorithm else ""
    except Exception:  # noqa: BLE001 - algoritmo sem hash (ed25519)
        sig = ""
    return {"cn": _nome(c.subject, NameOID.COMMON_NAME), "san": _san(c), "o": _nome(c.subject, NameOID.ORGANIZATION_NAME),
            "ou": _nome(c.subject, NameOID.ORGANIZATIONAL_UNIT_NAME), "l": _nome(c.subject, NameOID.LOCALITY_NAME),
            "st": _nome(c.subject, NameOID.STATE_OR_PROVINCE_NAME), "c": _nome(c.subject, NameOID.COUNTRY_NAME),
            "sujeito": nome_txt(c.subject), "emissor": nome_txt(c.issuer), "emissor_cn": _nome(c.issuer, NameOID.COMMON_NAME),
            "emissor_o": _nome(c.issuer, NameOID.ORGANIZATION_NAME),
            "inicio": nb.strftime("%Y-%m-%d %H:%M"), "fim": na.strftime("%Y-%m-%d %H:%M"), "dias": dias,
            "valido": nb <= agora() <= na, "serial": format(c.serial_number, "x"),
            "sha256": c.fingerprint(hashes.SHA256()).hex(":").upper(), "sha1": c.fingerprint(hashes.SHA1()).hex(":").upper(),
            "thumbprint": c.fingerprint(hashes.SHA1()).hex().upper(),
            "chave": tipo_chave(c.public_key()), "assinatura": sig, "ca": e_ca(c), "auto": c.issuer == c.subject,
            "versao": c.version.name}


def info_csr(r: x509.CertificateSigningRequest) -> dict:
    return {"cn": _nome(r.subject, NameOID.COMMON_NAME), "san": _san(r), "o": _nome(r.subject, NameOID.ORGANIZATION_NAME),
            "ou": _nome(r.subject, NameOID.ORGANIZATIONAL_UNIT_NAME), "l": _nome(r.subject, NameOID.LOCALITY_NAME),
            "st": _nome(r.subject, NameOID.STATE_OR_PROVINCE_NAME), "c": _nome(r.subject, NameOID.COUNTRY_NAME),
            "email": _nome(r.subject, NameOID.EMAIL_ADDRESS), "sujeito": nome_txt(r.subject),
            "chave": tipo_chave(r.public_key()), "assinatura_ok": r.is_signature_valid,
            "assinatura": r.signature_hash_algorithm.name.upper() if r.signature_hash_algorithm else ""}


def texto_openssl(pem: str, tipo: str = "x509") -> str:
    """Saida do 'openssl x509 -text -noout' (ou 'openssl req'); sem o binario, um resumo equivalente."""
    ob = shutil.which("openssl")
    if ob:
        try:
            p = subprocess.run([ob, "x509" if tipo == "x509" else "req", "-text", "-noout"], input=pem.encode(),
                               capture_output=True, timeout=15)
            if p.returncode == 0:
                return p.stdout.decode(errors="replace")
        except (OSError, subprocess.SubprocessError):
            pass
    if tipo != "x509":
        r = x509.load_pem_x509_csr(_b(pem))
        return json.dumps(info_csr(r), indent=2, ensure_ascii=False)
    c = x509.load_pem_x509_certificate(_b(pem))
    i = info(c)
    linhas = ["Certificate:", "    Data:", f"        Version: {c.version.value + 1}", f"        Serial Number: {i['serial']}",
              f"        Signature Algorithm: {i['assinatura']}", f"        Issuer: {c.issuer.rfc4514_string()}",
              "        Validity", f"            Not Before: {i['inicio']} UTC", f"            Not After : {i['fim']} UTC",
              f"        Subject: {c.subject.rfc4514_string()}", f"        Public Key: {i['chave']}", "        X509v3 extensions:"]
    for e in c.extensions:
        linhas.append(f"            {e.oid._name}{' (critical)' if e.critical else ''}:")
        linhas.append(f"                {e.value}")
    return "\n".join(linhas)


def thumbprint_pem(texto: str | None) -> str:
    """Thumbprint (SHA-1, hexadecimal sem ':') do primeiro certificado: o certificate_hash do IIS / Windows."""
    m = PEM_CERT_RE.search(_b(texto or ""))
    if not m:
        return ""
    try:
        return x509.load_pem_x509_certificate(m.group(0)).fingerprint(hashes.SHA1()).hex().upper()
    except ValueError:
        return ""


def pem(c: x509.Certificate) -> str:
    return c.public_bytes(serialization.Encoding.PEM).decode()


# ============================================================================ chave <-> certificado e cadeia
def _pub(obj) -> bytes:
    pk = obj.public_key()
    return pk.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)


def corresponde(chave, obj) -> bool:
    """A chave privada e a do certificado / CSR?"""
    return chave.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) == _pub(obj)


def _emitido_por(c, ca) -> bool:
    if c.issuer != ca.subject:
        return False
    try:
        c.verify_directly_issued_by(ca)
        return True
    except Exception:  # noqa: BLE001 - assinatura nao confere ou algoritmo nao suportado
        return False


def ordenar(certs: list, chave=None) -> tuple:
    """(folha, cadeia ordenada folha->raiz, avisos). A folha e a da chave privada; senao a que nao emitiu nenhuma."""
    unicos, vistos = [], set()
    for c in certs:
        f = c.fingerprint(hashes.SHA256())
        if f not in vistos:
            vistos.add(f)
            unicos.append(c)
    if not unicos:
        raise ErroCert("Falta o certificado.")
    avisos = []
    folha = None
    if chave is not None:
        folha = next((c for c in unicos if corresponde(chave, c)), None)
        if folha is None:
            raise ErroCert("A chave privada não corresponde a nenhum dos certificados indicados.")
    if folha is None:
        nao_ca = [c for c in unicos if not e_ca(c)]
        emissores = {c.issuer for c in unicos if c.issuer != c.subject}
        folha = (nao_ca or [c for c in unicos if c.subject not in emissores] or unicos)[0]
    cadeia, atual, resto = [], folha, [c for c in unicos if c is not folha]
    while True:
        prox = next((c for c in resto if _emitido_por(atual, c)), None) or next((c for c in resto if c.subject == atual.issuer), None)
        if not prox:
            break
        cadeia.append(prox)
        resto.remove(prox)
        atual = prox
    if atual.issuer != atual.subject:
        avisos.append(f"Cadeia incompleta: falta o certificado de '{nome_txt(atual.issuer)}' (subCA/CA).")
    if resto:
        avisos.append(f"{len(resto)} certificado(s) não pertence(m) à cadeia e foi(ram) ignorado(s): "
                      + "; ".join(nome_txt(c.subject) for c in resto))
    return folha, cadeia, avisos


# ============================================================================ exportacao
def chave_pem(chave, formato: str = "tradicional") -> str:
    """'tradicional' = BEGIN RSA PRIVATE KEY (PKCS#1) / BEGIN EC PRIVATE KEY; 'pkcs8' = BEGIN PRIVATE KEY."""
    fmt = serialization.PrivateFormat.TraditionalOpenSSL if formato != "pkcs8" and isinstance(
        chave, rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey | dsa.DSAPrivateKey) else serialization.PrivateFormat.PKCS8
    return chave.private_bytes(serialization.Encoding.PEM, fmt, serialization.NoEncryption()).decode()


def _cifra_p12(password: str, compat: bool):
    """Cifra do PKCS#12: moderna (AES-256) ou compativel (3DES/SHA-1: Windows Server 2016, Java 8 antigo)."""
    if not password:
        return serialization.NoEncryption()
    if not compat:
        return serialization.BestAvailableEncryption(password.encode())
    return (serialization.PrivateFormat.PKCS12.encryption_builder().kdf_rounds(50000)
            .key_cert_algorithm(pkcs12.PBES.PBESv1SHA1And3KeyTripleDESCBC).hmac_hash(hashes.SHA1()).build(password.encode()))


def pfx_legado(chave, folha, cadeia: list, password: str, nome: str = "certificado") -> bytes:
    """PFX para Windows Server 2012 / 2008: 3DES (PBE-SHA1-3DES) na chave e nos certificados e SEM MAC, como
    'openssl pkcs12 -export -certpbe PBE-SHA1-3DES -keypbe PBE-SHA1-3DES -nomac'. Usa o binario openssl."""
    import os
    import tempfile
    ob = shutil.which("openssl")
    if not ob:
        raise ErroCert("Para o PFX legado (Windows 2012) é preciso o openssl no servidor do portal.")
    d = tempfile.mkdtemp(prefix="portal-pfx-")
    try:
        src, dst = os.path.join(d, "in.pem"), os.path.join(d, "out.pfx")
        fd = os.open(src, os.O_WRONLY | os.O_CREAT, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(chave_pem(chave, "pkcs8") + pem(folha) + "".join(pem(c) for c in cadeia))
        env = {**os.environ, "PORTAL_PFX_PW": password}
        p = subprocess.run([ob, "pkcs12", "-export", "-certpbe", "PBE-SHA1-3DES", "-keypbe", "PBE-SHA1-3DES", "-nomac",
                            "-in", src, "-out", dst, "-name", re.sub(r"[^\w.* -]", "", nome)[:64] or "certificado",
                            "-passout", "env:PORTAL_PFX_PW"], capture_output=True, text=True, timeout=60, env=env)
        if p.returncode != 0 or not os.path.exists(dst):
            raise ErroCert("openssl pkcs12: " + (p.stderr or p.stdout).strip()[-400:])
        with open(dst, "rb") as f:
            return f.read()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def keystore(chave, folha, cadeia: list, password: str, alias: str = "tomcat", tipo: str = "PKCS12") -> bytes:
    """Keystore Java para o Tomcat: PKCS12 (Java 8u60+, keystoreType="PKCS12") ou JKS (pelo keytool do servidor)."""
    if len(password) < 6:
        raise ErroCert("A password do keystore tem de ter pelo menos 6 caracteres (exigência do Java).")
    alias = re.sub(r"[^A-Za-z0-9._-]", "", alias or "tomcat")[:64] or "tomcat"
    p12 = pkcs12.serialize_key_and_certificates(alias.encode(), chave, folha, cadeia or None, _cifra_p12(password, True))
    if tipo.upper() != "JKS":
        return p12
    kt = shutil.which("keytool")
    if not kt:
        raise ErroCert("Para JKS é preciso o keytool (Java) no servidor do portal (ex. apt install default-jre-headless). "
                       "Use o formato PKCS12: o Tomcat 8.5+ lê-o com keystoreType=\"PKCS12\".")
    import os
    import tempfile
    d = tempfile.mkdtemp(prefix="portal-ks-")
    try:
        src, dst = os.path.join(d, "in.p12"), os.path.join(d, "out.jks")
        fd = os.open(src, os.O_WRONLY | os.O_CREAT, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(p12)
        env = {**os.environ, "PORTAL_KS_PW": password}
        p = subprocess.run([kt, "-importkeystore", "-noprompt", "-srckeystore", src, "-srcstoretype", "PKCS12",
                            "-srcstorepass:env", "PORTAL_KS_PW", "-destkeystore", dst, "-deststoretype", "JKS",
                            "-deststorepass:env", "PORTAL_KS_PW", "-destkeypass:env", "PORTAL_KS_PW",
                            "-srcalias", alias, "-destalias", alias], capture_output=True, text=True, timeout=60, env=env)
        if p.returncode != 0 or not os.path.exists(dst):
            raise ErroCert("keytool: " + (p.stderr or p.stdout).strip()[-400:])
        with open(dst, "rb") as f:
            return f.read()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def exportar(r: dict, formato: str, password: str = "", formato_chave: str = "tradicional", compat: bool | str = False,
             alias: str = "tomcat", tipo_ks: str = "PKCS12") -> tuple[bytes, str, str]:
    """compat (PFX): False/'moderno' = AES-256; True/'compat' = 3DES/SHA-1 (Windows 2016, Java antigo);
    'legado' = 3DES sem MAC (Windows Server 2012)."""
    """(dados, nome do ficheiro, mimetype). r = registo da BD com segredos."""
    folha = x509.load_pem_x509_certificate(_b(r["cert_pem"]))
    cadeia = ler(r["cadeia_pem"] or "")["certs"] if r.get("cadeia_pem") else []
    chave = serialization.load_pem_private_key(_b(crypto.decrypt(r["chave_enc"])), None) if r.get("chave_enc") else None
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", (r["cn"] or r["nome"]).replace("*.", "wildcard.").replace("*", "wildcard")).strip("_") or "certificado"
    if formato == "pem_completo":
        if not chave:
            raise ErroCert("Este certificado não tem chave privada guardada.")
        txt = chave_pem(chave, formato_chave) + pem(folha) + "".join(pem(c) for c in cadeia)
        return txt.encode(), f"{base}.pem", "application/x-pem-file"
    if formato == "crt":
        return (pem(folha) + "".join(pem(c) for c in cadeia)).encode(), f"{base}.crt", "application/x-x509-ca-cert"
    if formato == "cert":
        return pem(folha).encode(), f"{base}.cert.crt", "application/x-x509-ca-cert"
    if formato == "key":
        if not chave:
            raise ErroCert("Este certificado não tem chave privada guardada.")
        return chave_pem(chave, formato_chave).encode(), f"{base}.key", "application/x-pem-file"
    if formato == "cadeia":
        if not cadeia:
            raise ErroCert("Não há subCA/CA guardadas.")
        return "".join(pem(c) for c in cadeia).encode(), f"{base}.ca-bundle.crt", "application/x-x509-ca-cert"
    if formato == "cer":
        return folha.public_bytes(serialization.Encoding.DER), f"{base}.cer", "application/pkix-cert"
    if formato == "p7b":
        return pkcs7.serialize_certificates([folha] + cadeia, serialization.Encoding.PEM), f"{base}.p7b", "application/x-pkcs7-certificates"
    if formato == "pfx":
        if not chave:
            raise ErroCert("Para PFX/P12 é preciso a chave privada.")
        if compat == "legado":
            return pfx_legado(chave, folha, cadeia, password, r["nome"] or base), f"{base}.legacy.pfx", "application/x-pkcs12"
        dados = pkcs12.serialize_key_and_certificates((r["nome"] or base).encode(), chave, folha, cadeia or None,
                                                      _cifra_p12(password, compat in (True, "compat")))
        return dados, f"{base}.pfx", "application/x-pkcs12"
    if formato == "keystore":
        if not chave:
            raise ErroCert("Para o keystore é preciso a chave privada.")
        return keystore(chave, folha, cadeia, password, alias, tipo_ks), f"{base}.keystore", "application/octet-stream"
    raise ErroCert("Formato desconhecido.")


# ============================================================================ certificados guardados (BD)
def listar() -> list[dict]:
    with store.tx() as t:
        rs = t.all("SELECT * FROM cert_certificados ORDER BY not_after, nome")
        eps = t.all("SELECT id, nome, host, porta, fingerprint, aliases_res, verificado_em FROM cert_endpoints")
    padrao = alerta_padrao()
    for r in rs:
        r["thumbprint"] = thumbprint_pem(r.get("cert_pem"))
        _calc(r, padrao)
        r["instalado"] = instalado_em(r["fingerprint"], eps)
    return rs


def instalado_em(fp: str, eps: list[dict]) -> list[dict]:
    """Servidores que apresentam o certificado (no DNS principal ou num DNS alternativo)."""
    out = []
    for e in eps:
        nomes = [e["host"]] if fp and e.get("fingerprint") == fp else []
        try:
            nomes += [a["nome"] for a in json.loads(e.get("aliases_res") or "[]") if fp and a.get("fingerprint") == fp]
        except ValueError:
            pass
        if nomes:
            out.append({**e, "nomes": nomes})
    return out


def _calc(r: dict, padrao: int) -> dict:
    r["tem_chave"] = bool(r.get("chave_enc"))
    r.pop("chave_enc", None)
    r["alerta"] = r.get("alerta_dias") or padrao
    if r.get("not_after"):
        fim = dt.datetime.fromisoformat(r["not_after"]).replace(tzinfo=dt.timezone.utc)
        r["dias"] = (fim - agora()).days
        r["estado"] = "expirado" if fim < agora() else ("a_expirar" if r["dias"] <= r["alerta"] else "ok")
    else:
        r["dias"], r["estado"] = None, "?"
    try:
        r["san_l"] = json.loads(r.get("san") or "[]")
    except ValueError:
        r["san_l"] = []
    return r


def obter(cid: int, segredos: bool = False) -> dict | None:
    with store.tx() as t:
        r = t.one("SELECT * FROM cert_certificados WHERE id = ?", (cid,))
    if not r or segredos:
        return r
    return _calc(r, alerta_padrao())


def alerta_padrao() -> int:
    try:
        return max(1, int(store.get_setting("cert_alerta_dias") or 30))
    except ValueError:
        return 30


def montar(textos: dict, ficheiros: list[tuple[str, bytes]], password: str) -> dict:
    """Junta o que foi colado (chave, certificado, subca, ca) e os ficheiros; devolve chave, folha, cadeia e avisos."""
    certs, chaves, avisos = [], [], []
    for campo in ("chave", "certificado", "subca", "ca"):
        v = (textos.get(campo) or "").strip()
        if v:
            d = ler(v, password)
            if campo == "chave" and not d["chaves"]:
                raise ErroCert("No campo da chave privada não há nenhuma chave (-----BEGIN ... PRIVATE KEY-----).")
            if campo != "chave" and not d["certs"]:
                raise ErroCert(f"No campo '{campo}' não há nenhum certificado (-----BEGIN CERTIFICATE-----).")
            certs += d["certs"]
            chaves += d["chaves"]
            avisos += d["avisos"]
    for nome, dados in ficheiros:
        try:
            d = ler(dados, password)
        except ErroCert as exc:
            raise ErroCert(f"{nome}: {exc}") from None
        certs += d["certs"]
        chaves += d["chaves"]
    if not certs:
        raise ErroCert("Indique o certificado (colado ou num ficheiro).")
    chave = None
    if chaves:
        chave = next((k for k in chaves for c in certs if corresponde(k, c)), None)
        if chave is None:
            raise ErroCert("A chave privada não corresponde ao certificado.")
    folha, cadeia, av = ordenar(certs, chave)
    return {"chave": chave, "folha": folha, "cadeia": cadeia, "avisos": avisos + av}


def guardar(f, ficheiros: list, por: str, cid: int | None = None) -> tuple[int, list]:
    antigo = obter(cid, segredos=True) if cid else None
    nome = str(f.get("nome") or "").strip()[:150]
    textos = {k: f.get(k) for k in ("chave", "certificado", "subca", "ca")}
    novo_material = any((v or "").strip() for v in textos.values()) or ficheiros
    avisos = []
    d = {"descricao": str(f.get("descricao") or "")[:500], "notas": str(f.get("notas") or "")[:5000],
         "alerta_dias": int(f.get("alerta_dias") or 0) or None, "atualizado_em": store.now()}
    if novo_material:
        m = montar(textos, ficheiros, str(f.get("password") or ""))
        avisos = m["avisos"]
        i = info(m["folha"])
        chave = m["chave"]
        if chave is None and antigo and antigo.get("chave_enc"):     # renovacao so com o certificado: manter a chave?
            k = serialization.load_pem_private_key(_b(crypto.decrypt(antigo["chave_enc"])), None)
            if corresponde(k, m["folha"]):
                chave = k
            else:
                avisos.append("A chave guardada não corresponde ao novo certificado: foi retirada.")
        d.update(cert_pem=pem(m["folha"]), cadeia_pem="".join(pem(c) for c in m["cadeia"]),
                 chave_enc=crypto.encrypt(chave_pem(chave, "pkcs8")) if chave else "",
                 cn=i["cn"], san=json.dumps(i["san"]), emissor=i["emissor"], serial=i["serial"],
                 not_before=i["inicio"].replace(" ", "T") + ":00", not_after=i["fim"].replace(" ", "T") + ":00",
                 fingerprint=i["sha256"], chave_tipo=i["chave"], aviso_em=None)
        nome = nome or i["cn"] or "certificado"
    elif not antigo:
        raise ErroCert("Indique o certificado.")
    if not nome:
        nome = antigo["nome"]
    d["nome"] = nome
    with store.tx() as t:
        if t.one("SELECT id FROM cert_certificados WHERE LOWER(nome) = ? AND id <> ?", (nome.lower(), cid or 0)):
            raise ErroCert("Já existe um certificado com esse nome.")
        if cid:
            t.update("cert_certificados", cid, d)
        else:
            d.update(criado_em=store.now(), criado_por=por)
            cid = t.insert("cert_certificados", d)
    return cid, avisos


def guardar_do_servidor(eid: int, por: str) -> int:
    """Guarda no portal (sem chave) a cadeia lida de um servidor."""
    e = obter_endpoint(eid)
    if not e or not e.get("cadeia_pem"):
        raise ErroCert("Verifique o servidor primeiro.")
    certs = ler(e["cadeia_pem"])["certs"]
    folha, cadeia, _ = ordenar(certs)
    i = info(folha)
    nome = f"{i['cn'] or e['host']} ({e['host']})"
    with store.tx() as t:
        ja = t.one("SELECT id FROM cert_certificados WHERE fingerprint = ?", (i["sha256"],))
        if ja:
            return ja["id"]
        if t.one("SELECT id FROM cert_certificados WHERE LOWER(nome) = ?", (nome.lower(),)):
            nome += f" {i['serial'][-6:]}"
        return t.insert("cert_certificados", {
            "nome": nome[:150], "descricao": f"Lido de {e['host']}:{e['porta']}", "cert_pem": pem(folha),
            "cadeia_pem": "".join(pem(c) for c in cadeia), "chave_enc": "", "cn": i["cn"], "san": json.dumps(i["san"]),
            "emissor": i["emissor"], "serial": i["serial"], "not_before": i["inicio"].replace(" ", "T") + ":00",
            "not_after": i["fim"].replace(" ", "T") + ":00", "fingerprint": i["sha256"], "chave_tipo": i["chave"],
            "criado_em": store.now(), "criado_por": por, "atualizado_em": store.now()})


def apagar(cid: int) -> None:
    with store.tx() as t:
        t.run("DELETE FROM cert_certificados WHERE id = ?", (cid,))


def detalhe(cid: int) -> dict | None:
    r = obter(cid, segredos=True)
    if not r:
        return None
    folha = x509.load_pem_x509_certificate(_b(r["cert_pem"]))
    cadeia = ler(r["cadeia_pem"])["certs"] if r.get("cadeia_pem") else []
    out = _calc(dict(r), alerta_padrao())
    out["info"] = info(folha)
    out["cadeia"] = [info(c) for c in cadeia]
    out["completa"] = bool(cadeia) and cadeia[-1].issuer == cadeia[-1].subject or folha.issuer == folha.subject
    _, _, out["avisos_cadeia"] = ordenar([folha] + cadeia)
    with store.tx() as t:
        eps = t.all("SELECT id, nome, host, porta, fingerprint, aliases_res, verificado_em FROM cert_endpoints ORDER BY nome")
    out["instalado"] = instalado_em(r["fingerprint"], eps)
    return out


# ============================================================================ servidores (verificacao pela rede)
def dominio(host: str) -> str:
    """Dominio para filtrar: os dois ultimos niveis (www.servicos.exemplo.pt -> exemplo.pt); IP -> 'IP'."""
    if _e_ip(host or ""):
        return "IP"
    partes = (host or "").lower().rstrip(".").split(".")
    if len(partes) >= 3 and len(partes[-1]) == 2 and partes[-2] in ("com", "gov", "org", "edu", "net", "co", "ac"):
        return ".".join(partes[-3:])        # ex. exemplo.gov.pt / exemplo.co.uk
    return ".".join(partes[-2:]) if len(partes) >= 2 else (host or "")


def listar_endpoints(filtros: dict | None = None) -> list[dict]:
    f = filtros or {}
    with store.tx() as t:
        es = t.all("SELECT * FROM cert_endpoints ORDER BY COALESCE(grupo, ''), nome, host")
        cs = {r["fingerprint"]: r for r in t.all("SELECT id, nome, fingerprint FROM cert_certificados")}
    padrao = alerta_padrao()
    for e in es:
        _calc_ep(e, padrao)
        e["certificado"] = cs.get(e["fingerprint"]) if e["fingerprint"] else None
        e["thumbprint"] = thumbprint_pem(e.get("cadeia_pem"))
        e["dominio"] = dominio(e["host"])
        e["dominios"] = {e["dominio"]} | {dominio(a) for a in e["aliases_l"]}
        e["grupo"] = e.get("grupo") or ""
    if f.get("grupo"):
        es = [e for e in es if (e.get("grupo") or "") == ("" if f["grupo"] == "-" else f["grupo"])]
    if f.get("dominio"):
        es = [e for e in es if f["dominio"] in e["dominios"]
              or any(h.endswith("." + f["dominio"]) for h in [e["host"]] + e["aliases_l"])]
    if f.get("estado"):
        es = [e for e in es if e["estado"] == f["estado"] or e["estado_pior"] == f["estado"]]
    if f.get("q"):
        q = f["q"].lower()
        es = [e for e in es if q in " ".join(str(e.get(k) or "") for k in ("nome", "host", "cn", "san", "emissor", "grupo", "notas", "aliases",
                                                                       "thumbprint", "aliases_res")).lower()
              or q.replace(":", "").replace(" ", "") == e["thumbprint"].lower()]
    return es


def grupos_e_dominios() -> tuple[list[str], list[str]]:
    with store.tx() as t:
        rs = t.all("SELECT host, grupo, aliases FROM cert_endpoints")
    doms = set()
    for r in rs:
        doms.add(dominio(r["host"]))
        try:
            doms |= {dominio(a) for a in json.loads(r["aliases"] or "[]")}
        except ValueError:
            pass
    return (sorted({r["grupo"] for r in rs if r["grupo"]}, key=str.lower), sorted(doms, key=lambda d: (d == "IP", d)))


def _calc_ep(e: dict, padrao: int) -> dict:
    e["alerta"] = e.get("alerta_dias") or padrao
    e["tipo_nome"] = TIPOS_SERVIDOR.get(e.get("tipo") or "outro", ("?", 0))[0]
    if e.get("not_after"):
        fim = dt.datetime.fromisoformat(e["not_after"]).replace(tzinfo=dt.timezone.utc)
        e["dias"] = (fim - agora()).days
        e["estado"] = "expirado" if fim < agora() else ("a_expirar" if e["dias"] <= e["alerta"] else "ok")
    else:
        e["dias"], e["estado"] = None, ("erro" if e.get("erro") else "?")
    try:
        e["san_l"] = json.loads(e.get("san") or "[]")
        e["det"] = json.loads(e.get("detalhe") or "{}")
    except ValueError:
        e["san_l"], e["det"] = [], {}
    try:
        e["aliases_l"] = json.loads(e.get("aliases") or "[]")
        res = {r["nome"]: r for r in json.loads(e.get("aliases_res") or "[]")}
    except ValueError:
        e["aliases_l"], res = [], {}
    ordem = {"ok": 0, "?": 1, "a_expirar": 2, "erro": 3, "expirado": 4}
    e["aliases_info"], pior = [], e["estado"]
    for a in e["aliases_l"]:
        r = dict(res.get(a) or {"nome": a, "erro": "", "pendente": True})
        if r.get("not_after"):
            fim = dt.datetime.fromisoformat(r["not_after"]).replace(tzinfo=dt.timezone.utc)
            r["dias"] = (fim - agora()).days
            r["estado"] = "expirado" if fim < agora() else ("a_expirar" if r["dias"] <= e["alerta"] else "ok")
        else:
            r["dias"], r["estado"] = None, ("erro" if r.get("erro") else "?")
        r["igual"] = bool(r.get("fingerprint")) and r.get("fingerprint") == e.get("fingerprint")
        if not r.get("erro") and r.get("fingerprint") and not r.get("nome_ok"):
            r["estado"] = "erro" if r["estado"] == "ok" else r["estado"]
            r["erro"] = "o nome não consta do certificado apresentado"
        e["aliases_info"].append(r)
        if ordem.get(r["estado"], 0) > ordem.get(pior, 0):
            pior = r["estado"]
    e["estado_pior"] = pior
    return e


def obter_endpoint(eid: int) -> dict | None:
    with store.tx() as t:
        return t.one("SELECT * FROM cert_endpoints WHERE id = ?", (eid,))


def guardar_endpoint(f, eid: int | None = None) -> int:
    host = str(f.get("host") or "").strip().lower()
    host = re.sub(r"^https?://", "", host).split("/")[0]
    if ":" in host and not host.startswith("["):
        host, _, p = host.rpartition(":")
        f = {**f, "porta": f.get("porta") or p}
    tipo = f.get("tipo") if f.get("tipo") in TIPOS_SERVIDOR else "outro"
    try:
        porta = int(f.get("porta") or TIPOS_SERVIDOR[tipo][1])
    except ValueError:
        porta = 0
    if not (HOST_RE.match(host) or _e_ip(host)):
        raise ErroCert("DNS / IP inválido.")
    if not 1 <= porta <= 65535:
        raise ErroCert("Porta inválida.")
    sni = str(f.get("sni") or "").strip().lower()
    if sni and not HOST_RE.match(sni):
        raise ErroCert("Nome SNI inválido.")
    grupo = re.sub(r"\s+", " ", str(f.get("grupo") or "")).strip()[:60] or None
    aliases = []
    for a in re.split(r"[\s,;]+", str(f.get("aliases") or "").lower()):
        a = re.sub(r"^https?://", "", a).split("/")[0].split(":")[0].rstrip(".")
        if not a or a == host or a in aliases:
            continue
        if not (HOST_RE.match(a) or _e_ip(a)):
            raise ErroCert(f"DNS alternativo inválido: {a}")
        aliases.append(a)
    if len(aliases) > 50:
        raise ErroCert("No máximo 50 DNS alternativos por servidor.")
    d = {"nome": (str(f.get("nome") or "").strip() or host)[:150], "host": host, "porta": porta, "tipo": tipo, "sni": sni or None,
         "grupo": grupo, "aliases": json.dumps(aliases) if aliases else None,
         "alerta_dias": int(f.get("alerta_dias") or 0) or None, "notas": str(f.get("notas") or "")[:2000]}
    with store.tx() as t:
        if t.one("SELECT id FROM cert_endpoints WHERE host = ? AND porta = ? AND COALESCE(sni, '') = ? AND id <> ?",
                 (host, porta, sni, eid or 0)):
            raise ErroCert("Esse servidor (DNS e porta) já está na lista.")
        if eid:
            t.update("cert_endpoints", eid, d)
        else:
            eid = t.insert("cert_endpoints", d)
    return eid


def apagar_endpoint(eid: int) -> None:
    with store.tx() as t:
        t.run("DELETE FROM cert_endpoints WHERE id = ?", (eid,))


def _e_ip(h: str) -> bool:
    try:
        ipaddress.ip_address(h.strip("[]"))
        return True
    except ValueError:
        return False


def ligar(host: str, porta: int, sni: str | None = None, timeout: int = 10, passo=None) -> dict:
    """Le a cadeia apresentada por um servidor TLS e verifica-a (confianca do sistema e nome).
    passo(texto, nivel) recebe cada fase (DNS, TCP, TLS, cadeia, confianca) para mostrar o progresso."""
    p = passo or (lambda *_a, **_k: None)
    nome = sni or (None if _e_ip(host) else host)
    out = {"host": host, "porta": porta, "sni": nome or "", "erro": "", "confiavel": False, "erro_confianca": "",
           "nome_ok": False, "protocolo": "", "cifra": ""}
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        ctx.minimum_version = ssl.TLSVersion.TLSv1
        ctx.set_ciphers("ALL:@SECLEVEL=0")
    except (ValueError, ssl.SSLError):
        pass
    t0 = dt.datetime.now()
    h = host.strip("[]")
    # 1) DNS
    p(f"DNS: a resolver {h}")
    try:
        ips = list(dict.fromkeys(a[4][0] for a in socket.getaddrinfo(h, porta, type=socket.SOCK_STREAM)))
    except socket.gaierror as exc:
        out["erro"] = f"DNS: o servidor do portal não resolve {h} ({exc.strerror})."
        p(out["erro"], "erro")
        return out
    out["ips"] = ips
    if not _e_ip(h):
        p(f"DNS: {h} → {', '.join(ips[:4])}", "ok")
    # 2) TCP (cada IP) e 3) TLS
    ultimo, ders, fase = "", [], "tcp"
    for ip in ips[:4]:
        fase = "tcp"
        p(f"TCP: a ligar a {ip}:{porta} (até {timeout} s)")
        try:
            with socket.create_connection((ip, porta), timeout=timeout) as s:
                fase = "tls"
                p(f"TLS: handshake com {ip}:{porta}" + (f" (SNI {nome})" if nome else " (sem SNI)"))
                s.settimeout(timeout)
                with ctx.wrap_socket(s, server_hostname=nome) as ss:
                    out["protocolo"], out["cifra"], out["ip"] = ss.version() or "", (ss.cipher() or ("",))[0], ip
                    p(f"TLS: {out['protocolo']} · {out['cifra']}", "ok")
                    if hasattr(ss, "get_unverified_chain"):          # Python 3.13+: a cadeia toda que o servidor enviou
                        try:
                            ders = [c if isinstance(c, bytes) else c.public_bytes(ssl._ssl.ENCODING_DER)
                                    for c in (ss.get_unverified_chain() or [])]
                        except (AttributeError, ValueError, ssl.SSLError):
                            ders = []
                    if not ders:
                        ders = [ss.getpeercert(binary_form=True)]
            break
        except (TimeoutError, socket.timeout):
            ultimo = (f"{ip}:{porta} não respondeu em {timeout} s — firewall entre o servidor do portal e o destino "
                      f"(porta filtrada) ou porta errada." if fase == "tcp" else
                      f"{ip}:{porta} aceitou a ligação mas não respondeu ao TLS em {timeout} s (não é HTTPS nesta porta?).")
        except ConnectionRefusedError:
            ultimo = f"{ip}:{porta}: ligação recusada — o servidor responde mas não há nada à escuta nesta porta."
        except OSError as exc:
            if isinstance(exc, ssl.SSLError):
                ultimo = f"{ip}:{porta}: erro TLS ({exc.reason or exc}) — o serviço nesta porta não é HTTPS ou recusou o handshake."
            elif getattr(exc, "errno", None) in (101, 113):
                ultimo = f"{ip}:{porta}: sem rota para o destino (rede/routing a partir do servidor do portal)."
            else:
                ultimo = f"{ip}:{porta}: {type(exc).__name__}: {exc}"
        if ultimo and not ders:
            p(ultimo, "erro")
    if not ders:
        out["erro"] = ultimo or "sem resposta"
        return out
    out["ms"] = int((dt.datetime.now() - t0).total_seconds() * 1000)
    certs = []
    for d in ders:
        try:
            certs.append(x509.load_der_x509_certificate(d))
        except (ValueError, TypeError):
            pass
    if not certs:
        out["erro"] = "O servidor não apresentou certificado."
        return out
    out["certs"] = certs
    out["cadeia_pem"] = "".join(pem(c) for c in certs)
    p(f"Cadeia: {len(certs)} certificado(s) · {_nome(certs[0].subject, NameOID.COMMON_NAME)} até "
      f"{_datas(certs[0])[1]:%Y-%m-%d}", "ok")
    # confianca e nome, com as CA do sistema
    p("Confiança: a validar a cadeia com as CAs do servidor do portal")
    v = ssl.create_default_context()
    v.check_hostname = False
    try:
        with socket.create_connection((host.strip("[]"), porta), timeout=timeout) as s, v.wrap_socket(s, server_hostname=nome):
            out["confiavel"] = True
    except ssl.SSLCertVerificationError as exc:
        out["erro_confianca"] = exc.verify_message or str(exc)
    except (OSError, ssl.SSLError) as exc:
        out["erro_confianca"] = str(exc)
    out["nome_ok"] = nome_coincide(certs[0], nome or host)
    p("Confiança: " + ("cadeia confiável" if out["confiavel"] else f"não confiável ({out['erro_confianca'][:160]})"),
      "ok" if out["confiavel"] else "aviso")
    p(f"Nome: {nome or host} " + ("consta do certificado (CN/SAN)" if out["nome_ok"] else "NÃO consta do certificado"),
      "ok" if out["nome_ok"] else "aviso")
    return out


def nome_coincide(c, nome: str) -> bool:
    nomes = [s[4:] for s in _san(c) if s.startswith("DNS:")] or [_nome(c.subject, NameOID.COMMON_NAME)]
    ips = [s[3:] for s in _san(c) if s.startswith("IP:")]
    if _e_ip(nome):
        return nome.strip("[]") in ips
    n = nome.lower().rstrip(".")
    for p in nomes:
        p = p.lower()
        if p == n or (p.startswith("*.") and n.count(".") == p.count(".") and n.endswith(p[1:])):
            return True
    return False


def verificar_endpoint(eid: int, passo=None) -> dict:
    e = obter_endpoint(eid)
    if not e:
        raise ErroCert("Servidor inexistente.")
    r = ligar(e["host"], e["porta"], e["sni"], passo=passo)
    d = {"verificado_em": store.now(), "erro": r["erro"][:500] or None}
    if not r["erro"]:
        i = info(r["certs"][0])
        _, _, av = ordenar(r["certs"])
        d.update(cn=i["cn"], san=json.dumps(i["san"]), emissor=i["emissor"], serial=i["serial"],
                 not_before=i["inicio"].replace(" ", "T") + ":00", not_after=i["fim"].replace(" ", "T") + ":00",
                 fingerprint=i["sha256"], cadeia_pem=r["cadeia_pem"], confiavel=1 if r["confiavel"] else 0,
                 nome_ok=1 if r["nome_ok"] else 0, protocolo=r["protocolo"],
                 detalhe=json.dumps({"erro_confianca": r["erro_confianca"], "avisos": av, "n": len(r["certs"]),
                                     "cifra": r["cifra"], "ms": r.get("ms")}))
    try:
        aliases = json.loads(e.get("aliases") or "[]")
    except ValueError:
        aliases = []
    if aliases:
        res = []
        for a in aliases:       # cada DNS alternativo: liga-se a esse nome, com SNI = esse nome
            if passo:
                passo(f"DNS alternativo {a}:")
            ra = ligar(a, e["porta"], a, timeout=8, passo=passo)
            x = {"nome": a, "erro": ra["erro"][:300], "verificado_em": store.now()}
            if not ra["erro"]:
                ia = info(ra["certs"][0])
                x.update(cn=ia["cn"], not_after=ia["fim"].replace(" ", "T") + ":00", fingerprint=ia["sha256"], thumbprint=ia["thumbprint"],
                         nome_ok=bool(ra["nome_ok"]), confiavel=bool(ra["confiavel"]), emissor=ia["emissor_cn"])
            res.append(x)
        d["aliases_res"] = json.dumps(res)
    with store.tx() as t:
        t.update("cert_endpoints", eid, d)
    return {**e, **d}


# ============================================================================ avisos (tarefa agendada)
def verificar_tudo(par: dict | None = None, prog=None) -> tuple[str, str]:
    """Verifica os servidores e avisa (eventos 'certificados.validade') dos certificados a expirar ou expirados.
    prog: _Progresso (verificacao pedida na pagina, com barra e detalhe)."""
    from . import eventos
    hoje = dt.date.today().isoformat()
    erros, n_ep = [], 0
    eps = listar_endpoints()
    if prog:
        prog.inicio(len(eps) + 1)
    for e in eps:
        try:
            if prog:
                prog.servidor(e)
            r = verificar_endpoint(e["id"], prog.passo if prog else None)
            if prog:
                prog.fim_servidor(e, r)
            n_ep += 1
        except Exception as exc:  # noqa: BLE001
            erros.append(f"{e['host']}: {exc}")
            if prog:
                prog.passo(f"{e['host']}: {exc}", "erro")
    if prog:
        prog.servidor({"nome": "Avisos de validade", "host": "", "porta": ""})
        prog.passo("A procurar certificados a expirar ou expirados (eventos e emails)")
    avisos = []
    for c in listar():
        if c["estado"] in ("a_expirar", "expirado") and c.get("aviso_em") != hoje:
            sit = c["estado"]
            tit = (f"Certificado {c['nome']} expirou há {-c['dias']} dia(s)" if sit == "expirado"
                   else f"Certificado {c['nome']} expira em {c['dias']} dia(s)")
            eventos.emitir("certificados.validade", sit, tit,
                           f"{c['cn']} · emissor {c['emissor']}\nVálido até {c['not_after'][:10]}."
                           + (f"\nInstalado em: {', '.join(x['nome'] for x in c['instalado'])}" if c["instalado"] else ""),
                           link=f"/certificados/{c['id']}")
            with store.tx() as t:
                t.run("UPDATE cert_certificados SET aviso_em = ? WHERE id = ?", (hoje, c["id"]))
            avisos.append(c["nome"])
    for e in listar_endpoints():
        if e.get("aviso_em") == hoje:
            continue
        sit = e["estado"] if e["estado"] in ("a_expirar", "expirado") else ("erro" if e.get("erro") else None)
        if sit and sit != "erro" and e["certificado"]:          # guardado no portal: ja avisado pelo certificado
            sit = None
        maus = [a for a in e["aliases_info"] if a["estado"] in ("a_expirar", "expirado", "erro")
                and (not a.get("igual") or (a.get("fingerprint") and not a.get("nome_ok")))]
        do_alias = False
        if not sit and maus:
            sit = max((a["estado"] for a in maus), key=["erro", "a_expirar", "expirado"].index)
            do_alias = True
        if not sit:
            continue
        tit = (f"Servidor {e['nome']}: problema em {len(maus)} DNS alternativo(s) ({', '.join(a['nome'] for a in maus[:3])})" if do_alias else
               f"Servidor {e['nome']}: não foi possível ler o certificado" if sit == "erro" else
               f"Servidor {e['nome']}: certificado " + (f"expirou há {-e['dias']} dia(s)" if sit == "expirado" else f"expira em {e['dias']} dia(s)"))
        extra = "".join(f"\nDNS alternativo {a['nome']}: " + (a.get("erro") or f"{a.get('cn')} até {(a.get('not_after') or '')[:10]}")
                        for a in maus)
        eventos.emitir("certificados.validade", sit, tit, f"{e['host']}:{e['porta']} · {e.get('cn') or ''}\n{e.get('erro') or ''}{extra}",
                       link="/certificados/servidores")
        with store.tx() as t:
            t.run("UPDATE cert_endpoints SET aviso_em = ? WHERE id = ?", (hoje, e["id"]))
        avisos.append(e["nome"])
    msg = f"{n_ep} servidor(es) verificado(s); {len(avisos)} aviso(s)" + (f": {', '.join(avisos[:10])}" if avisos else "") + "."
    if erros:
        msg += " Erros: " + "; ".join(erros[:5])
    if prog:
        prog.passo(f"{len(avisos)} aviso(s) enviado(s)" + (f": {', '.join(avisos[:10])}" if avisos else ""), "aviso" if avisos else "ok")
        prog.feitos += 1
    return ("aviso" if avisos or erros else "sucesso"), msg


# ============================================================================ verificacao pedida na pagina (progresso)
CHAVE_VERIF = "certificados:verificar"


class _Progresso:
    """Estado da verificacao em curso, guardado em cache_dados (visivel em qualquer worker), com o detalhe de cada
    fase (DNS, TCP, TLS, cadeia, confianca) de cada servidor."""

    def __init__(self, titulo: str):
        self.titulo, self.total, self.feitos, self.atual = titulo, 0, 0, ""
        self.linhas, self.res, self._t = [], [], 0.0
        self.t0 = time.time()

    def inicio(self, total: int) -> None:
        self.total = total
        self._gravar(True)

    def servidor(self, e: dict) -> None:
        self.atual = e.get("nome") or e.get("host") or ""
        alvo = f" ({e['host']}:{e['porta']})" if e.get("host") else ""
        self.linhas.append({"h": dt.datetime.now().strftime("%H:%M:%S"), "t": f"▶ {self.atual}{alvo}", "n": "titulo"})
        self._gravar(True)

    def passo(self, texto: str, nivel: str = "info") -> None:
        self.linhas.append({"h": dt.datetime.now().strftime("%H:%M:%S"), "t": "   " + texto, "n": nivel})
        self.linhas = self.linhas[-600:]
        self._gravar()

    def fim_servidor(self, e: dict, r: dict) -> None:
        self.feitos += 1
        if r.get("erro"):
            est, txt = "erro", r["erro"]
        else:
            dias = None
            try:
                dias = (dt.datetime.fromisoformat(r["not_after"][:19]) - dt.datetime.now()).days
            except (TypeError, ValueError, KeyError):
                pass
            est = "erro" if dias is not None and dias < 0 else ("aviso" if dias is not None and dias <= alerta_padrao()
                                                                else "ok")
            txt = f"{r.get('cn') or ''} · até {(r.get('not_after') or '')[:10]}" + (f" ({dias} dias)" if dias is not None else "")
        self.res.append({"id": e.get("id"), "nome": e.get("nome"), "estado": est, "texto": txt})
        self.linhas.append({"h": dt.datetime.now().strftime("%H:%M:%S"),
                            "t": "   " + {"ok": "✓ ", "aviso": "! ", "erro": "✗ "}[est] + txt, "n": est})
        self._gravar(True)

    def estado(self) -> dict:
        return {"titulo": self.titulo, "total": self.total, "feitos": self.feitos, "atual": self.atual,
                "linhas": self.linhas, "resultados": self.res, "segundos": round(time.time() - self.t0, 1)}

    def _gravar(self, ja: bool = False) -> None:
        if not ja and time.time() - self._t < 0.4:
            return
        self._t = time.time()
        with store.tx() as t:
            t.run("UPDATE cache_dados SET dados = ?, atualizado = ? WHERE chave = ?",
                  (json.dumps(self.estado()), store.now(), CHAVE_VERIF))


def verificar_em_fundo(ids: list[int] | None, utilizador: str, link: str = "/certificados/servidores") -> dict:
    """Arranca a verificacao (todos os servidores, com os avisos, ou so os ids) numa thread; o progresso le-se em
    progresso_verificacao(). Se ja houver uma a correr, devolve essa."""
    from . import tarefas_bg
    titulo = "Certificados · verificar " + ("todos os servidores" if not ids else f"{len(ids)} servidor(es)")
    if not tarefas_bg._reservar(CHAVE_VERIF, titulo, utilizador, link):
        return progresso_verificacao()
    prog = _Progresso(titulo)
    prog._gravar(True)

    def correr():
        if not ids:
            est, msg = verificar_tudo(prog=prog)
        else:
            prog.inicio(len(ids))
            n_err = 0
            for eid in ids:
                e = obter_endpoint(eid)
                if not e:
                    continue
                prog.servidor(e)
                try:
                    r = verificar_endpoint(eid, prog.passo)
                    prog.fim_servidor(e, r)
                    n_err += 1 if r.get("erro") else 0
                except ErroCert as exc:
                    prog.passo(str(exc), "erro")
            est, msg = ("aviso" if n_err else "sucesso"), f"{len(ids)} servidor(es) verificado(s)" + (f", {n_err} com erro" if n_err else "") + "."
        d = prog.estado()
        d.update(estado=est, msg=msg, fim=True)
        return d

    with tarefas_bg._TRAVA:
        tarefas_bg._LOCAL.add(CHAVE_VERIF)
    tarefas_bg._EXEC.submit(tarefas_bg._correr, CHAVE_VERIF, correr)
    return progresso_verificacao()


def progresso_verificacao() -> dict:
    from . import tarefas_bg
    r = tarefas_bg._resposta(tarefas_bg.obter(CHAVE_VERIF))
    d = r.get("dados") or {}
    return {"a_correr": r["a_atualizar"], "erro": r.get("erro"), "atualizado": r.get("atualizado"), **d}


# ============================================================================ ferramentas
def ferramenta_decoder(texto: str, password: str = "") -> dict:
    d = ler(texto, password)
    if not d["certs"]:
        if d["csrs"]:
            raise ErroCert("Isto é um CSR: use o CSR Decoder.")
        raise ErroCert("Não há certificados.")
    folha, cadeia, av = ordenar(d["certs"])
    return {"info": info(folha), "cadeia": [info(c) for c in cadeia], "avisos": av, "texto": texto_openssl(pem(folha)),
            "n": len(d["certs"])}


def ferramenta_csr(texto: str) -> dict:
    d = ler(texto)
    if not d["csrs"]:
        raise ErroCert("Não há nenhum CSR (-----BEGIN CERTIFICATE REQUEST-----).")
    r = d["csrs"][0]
    return {"info": info_csr(r), "texto": texto_openssl(r.public_bytes(serialization.Encoding.PEM).decode(), "req")}


def ferramenta_matcher(texto_a: str, texto_b: str, password: str = "") -> dict:
    a, b = ler(texto_a, password), ler(texto_b, password)
    objs = a["certs"] + a["csrs"] + b["certs"] + b["csrs"]
    chaves = a["chaves"] + b["chaves"]
    hashes_ = []
    for o in objs:
        hashes_.append(("certificado" if isinstance(o, x509.Certificate) else "CSR", o))
    if chaves and objs:
        ok = corresponde(chaves[0], objs[0])
        par = f"chave privada ↔ {hashes_[0][0]}"
    elif len(objs) >= 2:
        ok = _pub(objs[0]) == _pub(objs[1])
        par = f"{hashes_[0][0]} ↔ {hashes_[1][0]}"
    else:
        raise ErroCert("Indique dois de: certificado, CSR, chave privada.")
    md = lambda o: hashlib.sha256(_pub(o) if not hasattr(o, "private_bytes") else  # noqa: E731
                                  o.public_key().public_bytes(serialization.Encoding.DER,
                                                              serialization.PublicFormat.SubjectPublicKeyInfo)).hexdigest()
    lista = [{"tipo": t, "cn": _nome(o.subject, NameOID.COMMON_NAME), "hash": md(o)[:32]} for t, o in hashes_[:2]]
    lista += [{"tipo": "chave privada", "cn": tipo_chave(k), "hash": md(k)[:32]} for k in chaves[:1]]
    return {"corresponde": ok, "par": par, "itens": lista}


def ferramenta_converter(blobs: list, password: str, para: str, password_saida: str = "",
                         formato_chave: str = "tradicional", alias: str = "tomcat") -> tuple[bytes, str, str]:
    d = {"certs": [], "chaves": []}
    for b in blobs:
        if _b(b).strip():
            x = ler(b, password)
            d["certs"] += x["certs"]
            d["chaves"] += x["chaves"]
    if not d["certs"] and not d["chaves"]:
        raise ErroCert("Não há certificados nem chaves.")
    chave = d["chaves"][0] if d["chaves"] else None
    folha, cadeia, _ = ordenar(d["certs"], chave) if d["certs"] else (None, [], [])
    todos = ([folha] if folha else []) + cadeia
    if para == "pem":
        txt = (chave_pem(chave, formato_chave) if chave else "") + "".join(pem(c) for c in todos)
        return txt.encode(), "convertido.pem", "application/x-pem-file"
    if para == "der":
        if not folha:
            raise ErroCert("Não há certificado.")
        return folha.public_bytes(serialization.Encoding.DER), "convertido.cer", "application/pkix-cert"
    if para == "p7b":
        if not todos:
            raise ErroCert("Não há certificados.")
        return pkcs7.serialize_certificates(todos, serialization.Encoding.PEM), "convertido.p7b", "application/x-pkcs7-certificates"
    if para == "pfx":
        if not (chave and folha):
            raise ErroCert("Para PFX/P12 são precisos a chave privada e o certificado.")
        enc = serialization.BestAvailableEncryption(password_saida.encode()) if password_saida else serialization.NoEncryption()
        return (pkcs12.serialize_key_and_certificates(b"certificado", chave, folha, cadeia or None, enc), "convertido.pfx",
                "application/x-pkcs12")
    if para in ("keystore_p12", "keystore_jks"):
        if not (chave and folha):
            raise ErroCert("Para o keystore são precisos a chave privada e o certificado.")
        return (keystore(chave, folha, cadeia, password_saida, alias, "JKS" if para == "keystore_jks" else "PKCS12"),
                "convertido.keystore", "application/octet-stream")
    if para == "pfx_legado":
        if not (chave and folha):
            raise ErroCert("Para PFX/P12 são precisos a chave privada e o certificado.")
        return pfx_legado(chave, folha, cadeia, password_saida), "convertido.legacy.pfx", "application/x-pkcs12"
    if para == "pfx_compat":
        if not (chave and folha):
            raise ErroCert("Para PFX/P12 são precisos a chave privada e o certificado.")
        return (pkcs12.serialize_key_and_certificates(b"certificado", chave, folha, cadeia or None, _cifra_p12(password_saida, True)),
                "convertido.pfx", "application/x-pkcs12")
    if para == "key":
        if not chave:
            raise ErroCert("Não há chave privada.")
        return chave_pem(chave, formato_chave).encode(), "convertido.key", "application/x-pem-file"
    raise ErroCert("Formato de saída desconhecido.")


def ferramenta_checker(host: str, porta: int, sni: str = "") -> dict:
    host = re.sub(r"^https?://", "", host.strip().lower()).split("/")[0]
    if ":" in host and not host.startswith("["):
        host, _, p = host.rpartition(":")
        porta = int(p or porta)
    if not (HOST_RE.match(host) or _e_ip(host)):
        raise ErroCert("DNS / IP inválido.")
    r = ligar(host, porta, sni or None)
    if r["erro"]:
        raise ErroCert(f"{host}:{porta}: {r['erro']}")
    folha, cadeia, av = ordenar(r["certs"])
    try:
        ips = sorted({a[4][0] for a in socket.getaddrinfo(host.strip("[]"), porta, proto=socket.IPPROTO_TCP)})
    except OSError:
        ips = []
    return {"host": host, "porta": porta, "ips": ips, "info": info(folha), "cadeia": [info(c) for c in cadeia],
            "avisos": av, "confiavel": r["confiavel"], "erro_confianca": r["erro_confianca"], "nome_ok": r["nome_ok"],
            "protocolo": r["protocolo"], "cifra": r["cifra"], "ms": r.get("ms")}
