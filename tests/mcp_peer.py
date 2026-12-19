from mcp.server.fastmcp import FastMCP

server=FastMCP('fixture')

@server.tool()
def lookup(name: str) -> str:
    return 'catalog:' + name

@server.tool()
def hidden() -> str:
    return 'hidden'

@server.resource('demo://inventory')
def inventory() -> str:
    return 'inventory fixture'

@server.prompt()
def describe(name: str) -> str:
    return 'Describe ' + name

if __name__=='__main__':server.run(transport='stdio')
