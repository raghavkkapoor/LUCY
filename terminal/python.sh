# Puts a Python with only what Lucy needs into the app. Used by build.sh.
# Needs Python 3.11 from python.org. The app is $APP, its Python goes in $PY, and $SIGN is who signs it.

FRAMEWORK=/Library/Frameworks/Python.framework/Versions/3.11
SIGN="${SIGN:--}"  # "-" is a signature without a name, for this Mac only
OPTIONS=(--force --sign "$SIGN" --options runtime)
[ "$SIGN" = - ] || OPTIONS+=(--timestamp)

[ -x "$FRAMEWORK/bin/python3.11" ] || { echo "Python 3.11 from python.org is needed to build Lucy."; exit 1; }

# add_python <packages>: files and folders in site-packages
add_python() {
    local package from part
    mkdir -p "$PY/bin" "$PY/lib"
    cp "$FRAMEWORK/Resources/Python.app/Contents/MacOS/Python" "$PY/bin/python3"
    cp "$FRAMEWORK/Python" "$PY/Python"
    rsync -a --exclude={site-packages,test,tests,idlelib,tkinter,turtledemo,turtle.py,ensurepip,lib2to3,pydoc_data,__pycache__} \
        --exclude='config-3.11-darwin' --exclude='_tkinter*' --exclude='_test*' --exclude='_ctypes_test*' --exclude='_xx*' --exclude='xx*' \
        "$FRAMEWORK/lib/python3.11" "$PY/lib/"
    mkdir "$PY/lib/python3.11/site-packages"
    for package in "$@"; do
        from="$FRAMEWORK/lib/python3.11/site-packages/$package"
        [ -e "$from" ] || { echo "Missing package: python3.11 -m pip install requests beautifulsoup4 textual"; exit 1; }
        rsync -a --exclude=__pycache__ --exclude='*.so' "$from" "$PY/lib/python3.11/site-packages/"
    done
    chmod -R u+w "$PY"

    # Its parts look for each other in /Library/Frameworks. Make them look inside the app instead.
    install_name_tool -id "@executable_path/../Python" "$PY/Python" 2>/dev/null
    relink "$PY/Python"
    relink "$PY/bin/python3"
    for part in "$PY"/lib/python3.11/lib-dynload/*.so; do relink "$part"; done
}

relink() {
    local library name to
    for library in $(otool -L "$1" | awk '/^\t\/Library\/Frameworks\/Python.framework/ {print $1}' | sort -u); do
        name=$(basename "$library")
        if [ "$name" = Python ]; then
            to="@executable_path/../Python"
        else
            to="@executable_path/../lib/$name"
            if [ ! -e "$PY/lib/$name" ]; then
                cp "$FRAMEWORK/lib/$name" "$PY/lib/$name"
                chmod u+w "$PY/lib/$name"
                install_name_tool -id "$to" "$PY/lib/$name" 2>/dev/null
                relink "$PY/lib/$name"
            fi
        fi
        install_name_tool -change "$library" "$to" "$1" 2>/dev/null
    done
}

# sign_app <identifier> <entitlements> <folders with more Python code>
sign_app() {
    local name="$1" rights="$2"
    shift 2
    find "$PY" -type f \( -name '*.so' -o -name '*.dylib' -o -name Python \) -print0 | xargs -0 codesign "${OPTIONS[@]}" 2>/dev/null
    codesign "${OPTIONS[@]}" --identifier "$name.python" --entitlements "$rights" "$PY/bin/python3" 2>/dev/null
    # Compiled now, because nothing may be written into the app later. -s and -B keep the folders of this Mac out of it.
    "$PY/bin/python3" -I -B -m compileall -q -j 0 -s "$RES" --invalidation-mode unchecked-hash "$PY/lib/python3.11" "$@" >/dev/null
    codesign "${OPTIONS[@]}" --entitlements "$rights" "$APP" 2>/dev/null
    codesign --verify --deep --strict "$APP"
}

# make_dmg <name>: a disk image to hand the app out with
make_dmg() {
    mkdir "$WORK/$1"
    cp -R "$APP" "$WORK/$1/"
    ln -s /Applications "$WORK/$1/Applications"
    rm -f "$OUT/$1.dmg"
    hdiutil create -quiet -volname "$1" -srcfolder "$WORK/$1" -format ULFO "$OUT/$1.dmg"
    [ "$SIGN" = - ] || codesign --sign "$SIGN" --timestamp "$OUT/$1.dmg"
}
