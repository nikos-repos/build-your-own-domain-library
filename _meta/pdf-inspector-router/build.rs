use std::fs;

fn main() {
    println!("cargo:rerun-if-changed=Cargo.lock");

    let lock = fs::read_to_string("Cargo.lock").expect("failed to read Cargo.lock");
    let packages = lock.split("\n[[package]]").skip(1);
    let router = packages
        .clone()
        .find(|package| {
            field(package, "name = ") == Some(env!("CARGO_PKG_NAME"))
                && field(package, "version = ") == Some(env!("CARGO_PKG_VERSION"))
                && field(package, "source = ").is_none()
        })
        .expect("Cargo.lock is missing the router package");
    let dependencies = router
        .lines()
        .map(str::trim)
        .skip_while(|line| *line != "dependencies = [")
        .skip(1)
        .take_while(|line| *line != "]")
        .filter_map(|line| line.strip_prefix('"')?.strip_suffix("\","));

    for (name, variable) in [
        ("pdf-inspector", "PDF_INSPECTOR_REVISION"),
        ("lopdf", "LOPDF_REVISION"),
    ] {
        let dependency = dependencies
            .clone()
            .find(|dependency| dependency.split(' ').next() == Some(name))
            .unwrap_or_else(|| panic!("Cargo.lock is missing the router's {name} dependency"));
        let revision = locked_git_revision(packages.clone(), dependency);
        println!("cargo:rustc-env={variable}={revision}");
    }
}

/// @cc [label:architecture] pdf-inspector-router.locked-revisions
/// Cargo-generated dependency entries qualify their package name when it is ambiguous.
/// Match that identity before reading the commit from the package's Git source.
fn locked_git_revision<'a>(packages: impl Iterator<Item = &'a str>, dependency: &str) -> &'a str {
    let mut identity = dependency.splitn(3, ' ');
    let name = identity.next().expect("dependency name");
    let version = identity.next();
    let source = identity.next().map(|source| {
        source
            .strip_prefix('(')
            .and_then(|source| source.strip_suffix(')'))
            .unwrap_or_else(|| panic!("invalid Cargo.lock source qualifier for {dependency}"))
    });
    let mut matches = packages.filter(|package| {
        field(package, "name = ") == Some(name)
            && version.map_or(true, |version| field(package, "version = ") == Some(version))
            && source.map_or(true, |source| {
                field(package, "source = ").and_then(|value| value.split('#').next()) == Some(source)
            })
    });
    let package = matches
        .next()
        .unwrap_or_else(|| panic!("Cargo.lock is missing package {dependency}"));
    assert!(matches.next().is_none(), "ambiguous Cargo.lock package {dependency}");

    field(package, "source = ")
        .and_then(|source| source.strip_prefix("git+"))
        .and_then(|source| source.rsplit_once('#'))
        .map(|(_, revision)| revision)
        .filter(|revision| revision.len() == 40 && revision.bytes().all(|byte| byte.is_ascii_hexdigit()))
        .unwrap_or_else(|| panic!("Cargo.lock package {dependency} is missing a Git commit revision"))
}

fn field<'a>(package: &'a str, prefix: &str) -> Option<&'a str> {
    package.lines().find_map(|line| {
        line.strip_prefix(prefix)?
            .strip_prefix('"')?
            .strip_suffix('"')
    })
}
