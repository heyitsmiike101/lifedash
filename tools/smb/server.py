import binascii, logging, sys
from impacket import smbserver
from impacket.ntlm import compute_lmhash, compute_nthash
logging.basicConfig(level=logging.ERROR)
root = sys.argv[1]
srv = smbserver.SimpleSMBServer(listenAddress="127.0.0.1", listenPort=4445)
srv.addShare("RW", root + "/rw", "read write share", readOnly="no")
srv.addShare("RO", root + "/ro", "read only share", readOnly="yes")
srv.setSMB2Support(True)
srv.addCredential("demo", 0,
                  binascii.hexlify(compute_lmhash("secret")).decode(),
                  binascii.hexlify(compute_nthash("secret")).decode())
print("serving", flush=True)
srv.start()
