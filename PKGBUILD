pkgname=lsw
pkgver=0.01alpha1
pkgrel=2
pkgdesc="Run Windows applications and a Windows desktop on CachyOS with KDE Plasma"
arch=('x86_64')
url="https://github.com/The1UNeed/Linux-Subsystem-for-Windows"
depends=('python>=3.12' 'pyside6' 'qt6-svg' 'docker' 'polkit' 'freerdp>=2:3.29.0' 'xdg-utils' 'xorg-xwayland')
optdepends=('podman: alternative container runtime')
checkdepends=('desktop-file-utils')

# This local package builds directly from the checkout containing the PKGBUILD.
check() {
    desktop-file-validate "$startdir/packaging/lsw.desktop"
}

package() {
    cd "$startdir"
    local app="$pkgdir/usr/share/lsw/lsw"
    install -Dm644 -t "$app" lsw/*.py lsw/*.svg
    install -Dm644 -t "$app/oem" lsw/oem/*.ps1 lsw/oem/*.bat
    install -Dm755 packaging/lsw "$pkgdir/usr/bin/lsw"
    install -Dm755 packaging/enable-docker "$pkgdir/usr/lib/lsw/enable-docker"
    install -Dm644 packaging/lsw.desktop "$pkgdir/usr/share/applications/lsw.desktop"
    install -Dm644 lsw/icon.svg "$pkgdir/usr/share/icons/hicolor/scalable/apps/lsw.svg"
}
