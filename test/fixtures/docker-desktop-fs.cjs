// Model Unix socket entries when the test runner forbids binding AF_UNIX.
const fs = require("node:fs");
const { lstatSync, readdirSync, realpathSync } = fs;

// Model platforms where realpath fails on live sockets, even through aliases.
const rejectSocketRealpath = (realpath) => (path, options) => {
  if (fs.statSync(path, { throwIfNoEntry: false })?.isSocket()) {
    throw Object.assign(new Error(), { code: "EACCES" });
  }
  return realpath(path, options);
};
fs.realpathSync = rejectSocketRealpath(realpathSync);
fs.realpathSync.native = rejectSocketRealpath(realpathSync.native);

fs.lstatSync = (path, options) => {
  const entry = lstatSync(path, options);
  if (entry?.isFile() && fs.existsSync(path + ".fixture-socket")) {
    entry.isSocket = () => true;
  }
  return entry;
};

fs.readdirSync = (path, options) => {
  const error = process.env.TEST_DESKTOP_CONTEXT_ERROR;
  if (error && path === process.env.DOCKER_CONFIG + "/contexts/meta") {
    throw Object.assign(new Error(), { code: error });
  }
  return readdirSync(path, options);
};
